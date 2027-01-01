"""Phase 2: deterministic voice, frame timing, and independent timeline state."""
import copy
import json
from pathlib import Path

import pytest

from shared import speech_execution as speech
from shared.motion_segments import build_motion_segments
from shared.plan_cache import plan_digest
from shared.spatial_contract import VISIBILITY_REASONS, spatial_contract_findings
from step01_script_gen.constraints.world_state import present_timeline_shot_positions, replay_world_state
from step01_v2.chapter import compile_chapter
from step01_v2.compiler import CHAPTER_SCHEMA, SpatialIrError

FIXTURES = Path(__file__).with_name("fixtures")


def _trial():
    ir = json.loads((FIXTURES / "area.json").read_text(encoding="utf-8"))
    lines = ["封条还在吗？", "在。"]
    plan = {
        "main_events": ["值班员甲问封条是否完好", "技术员丙回答"],
        "required_facts": [],
        "shot_beats": ["节拍：甲问封条｜载体：台词1", "节拍：取景回忆｜载体：画面",
                       "节拍：丙确认｜载体：台词2"],
        "dialogue_lines": lines,
        "narration_lines": [],
        "hook_spoken": [],
        "lightweight_plan": {"contract_version": "lightweight_outline.v1"},
        "voice_units": [
            {"unit_uid": f"voice{i}", "source_kind": "novel_speech", "echo_text": text,
             "speaker": name, "voice_delivery": "spoken"}
            for i, (text, name) in enumerate(zip(lines, ("值班员甲", "技术员丙")), 1)
        ],
        "speech": {"schema": speech.SCHEMA, "version": speech.CONTRACT_VERSION,
                   "voices": {f"D{i}": {"voice_delivery": "spoken", "unit_uid": f"voice{i}"}
                              for i in (1, 2)}},
    }
    ir.update(schema=CHAPTER_SCHEMA, identity={"book_name": "匿名样例", "book_index": 1, "chapter_index": 1},
              plan_sha256=plan_digest(plan))
    motion = (("柜台上的反光逐渐收窄。", "值班员转头发问。"),
              ("焦点由门框移至桌边。", "机位停在工作桌边。"),
              ("画面稳定，值班员垂下手。", "画外传来短答，焦点回到柜台。"))
    for i, (row, pair) in enumerate(zip(ir["shots"], motion)):
        row.pop("duration_sec")
        row["duration_ms"] = 6000
        row["beat_refs"] = [i + 1]
        location = "前厅" if i != 1 else "工作站"
        row["visual"] = {
            "prompt": f"[中景] {location}的镜头观察，构图稳定，焦点落在门框旁的轮廓。",
            "main_subject": "值班员甲",
            "scene": location,
            "location": location,
            "time_of_day": "day",
        }
        first, last = row["frames"]
        first["t_ms"] = 0
        mid_a = {**first, "t_ms": 1500, "visual_note": pair[0]}
        mid_b = {**first, "t_ms": 4500, "visual_note": pair[1]}
        last["t_ms"] = 6000
        row["frames"] = [first, mid_a, mid_b, last]
        row["segments"] = [{"end_ms": 3000, "motion": pair[0]},
                           {"end_ms": 6000, "motion": pair[1]}]
    ir["shots"][0]["speech"] = [_window("D1", lines[0])]
    ir["shots"][2]["speech"] = [_window("D2", lines[1], visible=False)]
    return ir, plan


def _window(ref, text, *, visible=True):
    return {"voice_ref": ref, "text_span": [0, len(text)], "start_ms": 3000, "end_ms": 6000,
            "speaker_visibility": "on_screen" if visible else "unknown",
            "mouth_visibility": "visible" if visible else "out_of_frame",
            "sync_requirement": "performance" if visible else "none"}


def test_voice_schedule_carries_exact_spans_and_legacy_consumers_agree():
    ir, plan = _trial()
    snapshot = copy.deepcopy((ir, plan))
    compiled = compile_chapter(ir, plan)
    assert (ir, plan) == snapshot
    assert compiled == compile_chapter(ir, plan)
    first, second, third = compiled["shots"]
    assert [shot["subtitle"] for shot in (first, second, third)] == ["封条还在吗？", "", "在。"]
    assert first["narration_segment"] == "值班员甲：“封条还在吗？”"
    assert first["keyframes"][0]["t_sec"] == 1.5
    assert build_motion_segments(first) == [
        {"start": 0.0, "end": 3.0, "text": "柜台上的反光逐渐收窄"},
        {"start": 3.0, "end": 6.0, "text": "值班员转头发问"},
    ]
    report, issues = speech.gate_problems(compiled)
    assert not issues
    assert report["status"] == speech.STATUS_RESOLVED
    assert report["shots"][1]["windows"][0]["text"] == "封条还在吗？"
    assert report["shots"][3]["windows"][0]["text"] == "在。"
    assert not replay_world_state(compiled)["findings"]


def test_held_geometry_follows_owner_and_cross_space_keeps_unknown():
    ir, plan = _trial()
    script = compile_chapter(ir, plan)
    earlier, cut = script["shots"][:2]
    tail = next(p for p in earlier["frame_prop_states"]["lf"] if p["id"] == "folder")
    head = next(p for p in cut["frame_prop_states"]["ff"] if p["id"] == "folder")
    assert (tail["holder"], tail["space_id"], tail["region_id"]) == ("值班员甲", "hall", "counter")
    assert (head["holder"], head["space_id"], head["region_id"]) == ("值班员甲", "station", "door")
    guest = next(p for p in cut["frame_layouts"]["ff"] if p["name"] == "访客乙")
    assert "unknown" in VISIBILITY_REASONS
    assert (guest["presence"], guest["on_screen"], guest["visibility_reason"]) == ("present", False, "unknown")
    findings = spatial_contract_findings(script)
    assert not [f for f in findings if f["severity"] == "hard"]
    assert any(f["code"] == "spatial_visibility_unverified" for f in findings)


def test_flashback_uses_its_own_start_and_does_not_replace_present_tail():
    ir, plan = _trial()
    past_state = copy.deepcopy(ir["initial"])
    past_state["actors"]["staff"] = {"space_id": "station", "region_id": "door"}
    past_state["props"]["tray"]["location"] = {"space_id": "station", "region_id": "table"}
    ir["flashbacks"] = [{"id": "memory", "initial": past_state}]
    historical = ir["shots"][1]
    historical["timeline"] = "memory"
    historical["events"] = [event for event in historical["events"] if event["at"] != "ff"]
    present = ir["shots"][2]
    present["events"] = [event for event in present["events"] if event["at"] != "ff"]
    compiled = compile_chapter(ir, plan)
    assert list(present_timeline_shot_positions(compiled["shots"])) == [0, 2]
    report = replay_world_state(compiled)
    assert not report["findings"]
    assert report["shots"]["2"]["ff"]["props"]["tray"]["space_id"] == "station"
    assert report["shots"]["3"]["ff"]["props"]["tray"]["space_id"] == "hall"
    assert report["shots"]["3"]["ff"]["props"]["folder"]["state"] == "held"


@pytest.mark.parametrize(("path", "field", "value", "expected"), [
    (("speech", 0), "voice_ref", "D99", "UNKNOWN_REFERENCE"),
    (("speech", 0), "text_span", [0, 50], "INVALID_TEXT_SPAN"),
    (("speech", 0), "text", "unlocked rewrite", "INVALID_IR"),
    (("speech", 0), "start_ms", 6000, "INVALID_TIME"),
    (("speech", 0), "end_ms", 6001, "INVALID_TIME"),
    (("speech", 0), "end_ms", 3101, "speech_window_overflow_planned"),
    (("speech", 0), "speaker_visibility", "off_screen", "SPEAKER_VISIBILITY_CONFLICT"),
    (("frames", 0), "t_ms", False, "INVALID_TIME"),
    (("frames", 1), "t_ms", 0, "INVALID_TIME"),
    (("frames", 3), "t_ms", 5900, "INVALID_TIME"),
    (("frames", 1), "t_ms", 3000, "LEGACY_KEYFRAME_AT_BOUNDARY"),
    (("segments", 1), "end_ms", 5000, "INVALID_SEGMENT"),
])
def test_single_source_diagnostic(path, field, value, expected):
    ir, plan = _trial()
    ir["shots"][0][path[0]][path[1]][field] = value
    with pytest.raises(SpatialIrError) as exc:
        compile_chapter(ir, plan)
    assert exc.value.code == expected
    assert exc.value.path


def test_identical_voice_id_from_another_plan_is_not_interchangeable():
    ir, plan = _trial()
    plan["dialogue_lines"][0] = "门关了吗？"
    with pytest.raises(SpatialIrError, match="not the plan frozen") as exc:
        compile_chapter(ir, plan)
    assert (exc.value.code, exc.value.path) == ("PLAN_BINDING_MISMATCH", "plan_sha256")


def test_missing_window_cannot_be_replaced_by_motion_prose():
    ir, plan = _trial()
    ir["shots"][0]["segments"][1]["motion"] = "画面聚焦封条，内部注释记下需要问的对象"
    ir["shots"][0]["speech"] = []
    with pytest.raises(SpatialIrError) as exc:
        compile_chapter(ir, plan)
    assert exc.value.code == "speech_window_missing"


def test_conflicting_mouth_action_is_blocked_by_existing_speech_gate():
    ir, plan = _trial()
    ir["shots"][0]["mouth_blocks"] = [{"actor_id": "staff", "start_ms": 3400, "end_ms": 4000,
                                       "reason": "嘴叼夹子"}]
    with pytest.raises(SpatialIrError) as exc:
        compile_chapter(ir, plan)
    assert exc.value.code == "speech_mouth_conflict"



@pytest.mark.parametrize("version,episode", [(1, False), (2, False), (2, True)])
def test_real_isolated_commit_binds_versioned_handoff(tmp_path, version, episode):
    """The semantic service alone is stubbed; no stub files can reach formal output."""
    import os
    import subprocess
    import sys

    root = Path(__file__).resolve().parents[2]
    ir, plan = _trial() if version == 1 else _director2()
    if version == 2:
        ir["props"].append({"id": "future", "label": "新设备"})
        ir["initial"]["props"]["future"] = {"state": "not_present"}
    # This positive control keeps coverage full throughout the first shot so
    # legacy entry/occlusion semantics cannot confuse the compatibility test.
    source_frames = ir["shots"][0]["frames"]
    if version == 2:
        source_frames = [source_frames["first"], *source_frames["samples"], source_frames["last"]]
    for frame in source_frames:
        frame["framing"] = {"space_id": "hall", "coverage": "full"}
    if episode:
        plan["episode_context"] = {"episode_index": 1, "episode_count": 2}
        ir["plan_sha256"] = plan_digest(plan)
    (tmp_path / "trial.json").write_text(json.dumps([ir, plan], ensure_ascii=False), encoding="utf-8")
    env = dict(os.environ, PYTHONPATH=str(root), PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1",
               OUTPUT_BASE=str(tmp_path / "output"), BOOK_NAME=ir["identity"]["book_name"],
               NOVEL_NAME="isolated_phase2_test", BOOK_INDEX="1", NOVEL_CHAPTER="1",
               HOOK_ENABLED="0", STEP01_AUDIT_ONLY="1", EPISODE_SPLIT_ENABLED="0",
               DURATION_MIN_SEC="12", DURATION_TARGET_MIN_SEC="15",
               DURATION_TARGET_MAX_SEC="22", DURATION_MAX_SEC="30",
               STEP01_LOG_PATH=str(tmp_path / "step01.log"), FORCE_REGEN="1")
    if episode:
        env.update(STEP01_EPISODE="1", EPISODE_DIR=str(tmp_path / "output" / env["NOVEL_NAME"]
                   / ("part_01_" + env["BOOK_NAME"]) / "chapter_001" / "ep_01"))
    proc = subprocess.run([sys.executable, "-B", "-c", _COMMIT_CHILD], cwd=tmp_path,
                          env=env, capture_output=True, text=True, encoding="utf-8", timeout=90)
    assert proc.returncode == 0, proc.stdout[-2500:] + proc.stderr[-4000:]
    if episode:
        env.update(STEP01_EPISODE="2", EPISODE_DIR=str(Path(env["EPISODE_DIR"]).with_name("ep_02")))
        proc = subprocess.run([sys.executable, "-B", "-c", _COMMIT_CHILD], cwd=tmp_path,
                              env=env, capture_output=True, text=True, encoding="utf-8", timeout=90)
        assert proc.returncode == 0, proc.stdout[-2500:] + proc.stderr[-4000:]


_COMMIT_CHILD = """
import copy
import json
import socket
from pathlib import Path
from unittest.mock import patch
from shared.quality_gate import compute_script_revision
from shared.plan_cache import plan_digest
from step01_script_gen.plan_feasibility_parts.contract_checks import plan_identity
from step01_script_gen import audit
from step01_script_gen import main
from step01_script_gen.orchestrator import runtime as rt
from step01_v2.chapter import compile_chapter
from step01_v2.compiler import SpatialIrError
from step01_v2.handoff import build_bound_handoff, verify_next_initial
from step01_v2.repair import DirectorRepair

ir, plan = json.loads(Path("trial.json").read_text(encoding="utf-8"))
root = Path.cwd() / "output"
directory = Path(rt.CHAPTER_DIR).resolve()
assert directory.is_relative_to(root.resolve()), directory
directory.mkdir(parents=True, exist_ok=True)
calls = []

def offline(*args, **kwargs):
    raise AssertionError("Network forbidden in offline commit test")

def audit_stub(novel, plan, script, **kw):
    calls.append(compute_script_revision(script))
    return audit.AuditResult("ok", [], "")

source_text = '值班员甲问：“封条还在吗？”技术员丙答：“在。”'
session = None
if ir["schema"].endswith("/2"):
    session = DirectorRepair(ir, plan, request_compile_patch=offline, request_audit_patch=offline,
                             compile_limit=0, audit_limit=0)
candidate = compile_chapter(ir, plan) if session is None else session.compile_initial()
with patch.object(socket.socket, "connect", offline), patch.object(audit, "run_same_model_audit_with_status", audit_stub):
    if session:
        _, unbound = main._commit_step01_outputs(candidate, source_text, plan=plan, bind_identity=True,
                                                prior_handoff_revision="")
        assert unbound["status"] == "BLOCK", unbound
        assert "verified Authoring IR session" in unbound["detail"], unbound
        spoiled = copy.deepcopy(candidate)
        spoiled["shots"][0]["subtitle"] = "错误字幕"
        _, tampered = main._commit_step01_outputs(spoiled, source_text, plan=plan, bind_identity=True,
                                                 prior_handoff_revision="", director_repair=session)
        assert tampered["status"] == "BLOCK", tampered
        assert "director_projection_drift: shots[0].subtitle" in tampered["detail"], tampered
        assert not calls, calls
        other = copy.deepcopy(plan)
        other["required_handoffs"] = [{"id": "new-goal", "beat_ref": 1, "prop_id": "folder",
            "giver_id": "guest", "receiver_id": "staff", "reach": {
                "giver": {"space_id": "hall", "region_id": "bench"},
                "receiver": {"space_id": "hall", "region_id": "counter"}}}]
        assert plan_identity(other) == plan_identity(plan)
        assert plan_digest(other) != plan_digest(plan)
        for mismatch in (other, None):
            _, blocked = main._commit_step01_outputs(candidate, source_text, plan=mismatch, bind_identity=True,
                                                      prior_handoff_revision="", director_repair=session)
            assert blocked["status"] == "BLOCK", blocked
            assert blocked["blocking"][0]["code"] == "PLAN_BINDING_MISMATCH", blocked
            assert blocked["audit_status"] == "not_run" and "checkpoint_cp2" not in blocked, blocked
            assert not calls and session.audit_calls == 0 and not rt.OUTPUT_FILE.is_file()
        def check_final(final):
            assert final["script_revision"] == compute_script_revision(final)
            return [{"code": "DIRECTOR_PROJECTION_DRIFT", "detail": "injected after successful audit"}]

        _, rejected = main._commit_step01_outputs(
            copy.deepcopy(candidate), source_text, plan=plan, bind_identity=True,
            prior_handoff_revision="", director_repair=session, final_candidate_check=check_final,
        )
        assert rejected["status"] == "BLOCK", rejected
        assert rejected["blocking"][0]["code"] == "DIRECTOR_PROJECTION_DRIFT", rejected
        assert len(calls) == 1 and not rt.OUTPUT_FILE.is_file()
        blocked = json.loads((directory / "step01_commit.json").read_text(encoding="utf-8"))
        assert blocked["status"] == "BLOCK"
        assert not (directory / "step01_adoption.json").exists()
        calls.clear()
    supplied = {k: copy.deepcopy(plan[k]) for k in reversed(plan)}
    prior = ""
    if directory.name == "ep_02":
        prior = json.loads((directory.parent / "ep_01" / "step01_commit.json").read_text(encoding="utf-8"))["script_revision"]
    saved, result = main._commit_step01_outputs(candidate, source_text, plan=supplied, bind_identity=True,
                                                prior_handoff_revision=prior, director_repair=session)
assert result["status"] == "COMMITTED", (result["detail"], result.get("blocking"))
assert len(calls) == 1, calls
verified = build_bound_handoff(ir, plan, directory)
if plan.get("episode_context"):
    from step01_v2.episodes import _verified_revision
    (directory / "director_ir.json").write_text(json.dumps(ir), encoding="utf-8")
    (directory / "director_handoff.json").write_text(json.dumps(verified), encoding="utf-8")
    if directory.name == "ep_01":
        (directory.parent / "episode_plan.json").write_text(json.dumps({"episode_count": 2}), encoding="utf-8")
    assert _verified_revision(directory, plan_digest(plan)) == result["revision"]
assert verified["source_binding"]["script_revision"] == result["revision"]
assert verified["source_binding"]["chapter_index"] == 1
assert verified["props"]["tray"]["location"]["space_id"] == "hall"

if ir["schema"].endswith("/2"):
    assert verified["props"]["future"] == {"label": "新设备", "state": "not_present"}

following = copy.deepcopy(ir)
following["identity"]["chapter_index"] = 2
following["initial"]["actors"] = {key: actor["location"] for key, actor in verified["actors"].items()}
following["initial"]["props"] = {
    key: {k: v for k, v in prop.items() if k != "label"} for key, prop in verified["props"].items()
}
args = dict(prior_source=ir, prior_plan=plan, prior_dir=directory)
if directory.name == "ep_02":
    from step01_v2.handoff import read_chapter_history
    next_dir = directory.parent.parent / "chapter_002"
    predecessor, history = read_chapter_history(next_dir, following["identity"])
    assert predecessor == directory and [h["episode_index"] for h in history] == [1, 2]
    args.update(current_dir=next_dir)
elif directory.name == "ep_01":
    from step01_v2.handoff import read_chapter_history
    following["identity"]["chapter_index"] = 1
    next_dir = directory.parent / "ep_02"
    next_plan = dict(plan, episode_context={"episode_index": 2, "episode_count": 2})
    following["plan_sha256"] = plan_digest(next_plan)
    args.update(current_dir=next_dir, current_plan=next_plan)
    predecessor, history = read_chapter_history(next_dir, following["identity"])
    assert predecessor == directory and history[-1]["source_binding"]["episode"] == "ep_01"
    try:
        verify_next_initial(following, verified, **dict(args, current_dir=directory.parent / "ep_03"))
    except SpatialIrError as exc:
        assert exc.code == "HANDOFF_IDENTITY_MISMATCH"
    else:
        raise AssertionError("accepted skipped episode")
    assert verify_next_initial(following, verified, **args) == result["revision"]
    Path("first-initial.json").write_text(json.dumps(ir["initial"]), encoding="utf-8")
    Path("trial.json").write_text(json.dumps([following, next_plan]), encoding="utf-8")
    raise SystemExit(0)
assert verify_next_initial(following, verified, **args) == result["revision"]
for field, bad, expected in (
    ("identity", {**following["identity"], "chapter_index": 3}, "HANDOFF_IDENTITY_MISMATCH"),
    ("identity", {**following["identity"], "book_name": "other"}, "HANDOFF_IDENTITY_MISMATCH"),
    ("identity", {**following["identity"], "book_index": 2}, "HANDOFF_IDENTITY_MISMATCH"),
    ("initial", json.loads(Path("first-initial.json").read_text(encoding="utf-8"))
     if directory.name == "ep_02" else ir["initial"], "HANDOFF_STATE_MISMATCH"),
):
    changed = copy.deepcopy(following)
    changed[field] = bad
    try:
        verify_next_initial(changed, verified, **args)
    except SpatialIrError as exc:
        assert exc.code == expected, exc.as_dict()
    else:
        raise AssertionError("accepted wrong predecessor or initial state")

damaged = copy.deepcopy(verified)
damaged["source_binding"]["script_revision"] = "different"
try:
    verify_next_initial(following, damaged, **args)
except SpatialIrError as exc:
    assert exc.code == "STALE_OR_TAMPERED_HANDOFF", exc.as_dict()
else:
    raise AssertionError("accepted tampered handoff")
changed_source = copy.deepcopy(ir)
frames = changed_source["shots"][0]["frames"]
(frames["first"] if isinstance(frames, dict) else frames[0])["visual_note"] += "另一个修订"
try:
    build_bound_handoff(changed_source, plan, directory)
except SpatialIrError as exc:
    assert exc.code == "HANDOFF_SOURCE_MISMATCH", exc.as_dict()
else:
    raise AssertionError("accepted a mismatched IR with identical spatial state")
with (directory / "chapter_outline.cache.json").open("a", encoding="utf-8") as stream:
    stream.write(" ")
try:
    build_bound_handoff(ir, plan, directory)
except SpatialIrError as exc:
    assert exc.code == "HANDOFF_COMMIT_UNVERIFIED", exc.as_dict()
else:
    raise AssertionError("accepted tampered legacy plan cache")
"""


def test_same_dialogue_text_cannot_silently_change_speaker_in_legacy():
    ir, plan = _trial()
    plan["dialogue_lines"][1] = plan["dialogue_lines"][0]
    plan["voice_units"][1]["echo_text"] = plan["voice_units"][0]["echo_text"]
    ir["plan_sha256"] = plan_digest(plan)
    with pytest.raises(SpatialIrError) as exc:
        compile_chapter(ir, plan)
    assert exc.value.code == "LEGACY_VOICE_AMBIGUOUS"


def test_rendered_flashback_tail_cannot_be_handed_to_next_chapter():
    from step01_script_gen.chapter_handoff import export_handoff

    ir, plan = _trial()
    past = copy.deepcopy(ir["initial"])
    past["props"]["tray"]["location"] = {"space_id": "station", "region_id": "table"}
    ir["flashbacks"] = [{"id": "ending_memory", "initial": past}]
    past_shot = copy.deepcopy(ir["shots"][1])
    past_shot["timeline"] = "ending_memory"
    past_shot["events"] = []
    ir["shots"].append(past_shot)
    script = compile_chapter(ir, plan)
    assert list(present_timeline_shot_positions(script["shots"])) == [0, 1, 2]
    prior = export_handoff(script, chapter_index=1, revision="isolated", rule_fingerprint="offline")
    assert prior["scene_tail"]["location"] == "前厅"
    assert prior["rendered_scene_tail"]["location"] == "工作站"
    assert prior["rendered_scene_tail"]["timeline"] == "flashback"


def _director2():
    from step01_v2.compiler import DIRECTOR_SCHEMA

    ir, plan = _trial()
    ir["schema"] = DIRECTOR_SCHEMA
    for shot in ir["shots"]:
        frames = shot["frames"]
        old_events = shot.pop("events", [])
        frame_ids = ("ff", "kf0", "kf1", "lf")
        for frame, fid in zip(frames, frame_ids):
            time = frame.pop("t_ms")
            if fid in ("kf0", "kf1"):
                index = (time >= 3000)
                frame.update(segment_index=int(index), offset_ms=time - 3000 * index)
            frame["events"] = [{k: v for k, v in e.items() if k != "at"}
                               for e in old_events if e["at"] == fid]
        shot["frames"] = {"first": frames[0], "last": frames[-1], "samples": frames[1:-1]}
    return ir, plan


def test_director2_keeps_legacy_times_and_event_geometry():
    old, plan = _trial()
    new, _ = _director2()
    a, b = compile_chapter(old, plan), compile_chapter(new, plan)
    a.pop("step01_v2_source_sha256")
    b.pop("step01_v2_source_sha256")
    assert all(shot.pop("director_state_delta")["status"] in {"changed", "unchanged"} for shot in b["shots"])
    assert all(shot.pop("motion_segments") for shot in b["shots"])
    assert a == b
    assert not replay_world_state(b)["findings"]
    assert not [f for f in spatial_contract_findings(b) if f["severity"] == "hard"]


@pytest.mark.parametrize(("target", "key", "value", "code"), [
    (("frames", "samples", 0), "segment_index", 2, "INVALID_SEGMENT_REFERENCE"),
    (("frames", "samples", 0), "segment_index", True, "INVALID_SEGMENT_REFERENCE"),
    (("frames", "samples", 0), "offset_ms", 0, "INVALID_TIME"),
    (("frames", "samples", 0), "offset_ms", 3000, "KEYFRAME_OUTSIDE_SEGMENT"),
    (("frames", "samples", 0), "t_ms", 3000, "INVALID_IR"),
    (("frames", "samples", 0), "events", [{"at": "kf9", "op": "move", "actor_id": "staff",
                                "to": {"space_id": "hall", "region_id": "counter"},
                                "basis": "walk"}], "INVALID_IR"),
    (("frames", "samples", 1), "segment_index", 0, "INVALID_TIME"),
    ((), "events", [], "INVALID_IR"),
    (("frames",), "last", None, "INVALID_IR"),
])
def test_director2_framing_and_events_reject_mixed_or_invalid_protocol(target, key, value, code):
    ir, plan = _director2()
    shot = ir["shots"][0]
    for part in target:
        shot = shot[part]
    shot[key] = value
    with pytest.raises(SpatialIrError) as caught:
        compile_chapter(ir, plan)
    assert caught.value.code == code


def test_director2_flashback_does_not_fabricate_a_position_or_leak_into_present():
    from step01_script_gen.audit import _compact_script

    ir, plan = _director2()
    state = copy.deepcopy(ir["initial"])
    state["actors"]["staff"] = {"space_id": "station", "region_id": "door"}
    state["props"] = {"tray": {"state": "not_present"}, "folder": {"state": "unknown"}}
    ir["flashbacks"] = [{"id": "then", "initial": state}]
    ir["shots"][1]["timeline"] = "then"
    for i in (1, 2):
        ir["shots"][i]["frames"]["first"]["events"] = []
    script = compile_chapter(ir, plan)
    report = replay_world_state(script)
    assert not report["findings"]
    assert not [f for f in spatial_contract_findings(script) if f["severity"] == "hard"]
    assert report["shots"]["2"]["ff"]["props"] == {}
    assert report["shots"]["3"]["ff"]["props"]["tray"]["space_id"] == "hall"
    past = _compact_script(script)["shots"][1]["director_prop_availability"]
    assert {(row["id"], row["state"]) for row in past} == {("tray", "not_present"), ("folder", "unknown")}
    assert "director_prop_availability" not in script["shots"][2]
    state["props"]["folder"]["actor_id"] = "staff"
    with pytest.raises(SpatialIrError) as caught:
        compile_chapter(ir, plan)
    assert caught.value.path == "flashbacks[0].initial.props.folder"


def test_director2_repair_only_known_scalar_then_rechecks_full_chapter():
    from step01_v2.authoring import compile_with_local_repair

    ir, plan = _director2()
    ir["shots"][0]["speech"][0]["voice_ref"] = "staff"
    ir["shots"][2]["speech"][0]["voice_ref"] = "tech"
    baseline = copy.deepcopy(ir)
    packets = []

    def patch(packet):
        packets.append(packet)
        assert len(packet["legal_voices"]) == 1
        return {"path": packet["error"]["path"], "replace": next(iter(packet["legal_voices"]))}

    script, final = compile_with_local_repair(ir, plan, patch)
    assert ir == baseline
    assert len(packets) == 2
    assert script["shots"][2]["subtitle"] == "在。"
    assert final == _director2()[0]
    packets.clear()
    with pytest.raises(SpatialIrError) as caught:
        compile_with_local_repair(ir, plan, patch, limit=1)
    assert caught.value.path == "shots[2].speech[0].voice_ref"
    assert len(packets) == 1 and ir == baseline


@pytest.mark.parametrize("edit", [
    {"path": "shots[0].speech[0].start_ms", "replace": "D1"},
    {"path": "shots[0].speech[0].voice_ref", "replace": "D2"},
    {"path": "shots[0].speech[0].voice_ref", "replace": "D1", "extra": []},
])
def test_director2_repair_rejects_wrong_path_and_wrong_voice(edit):
    from step01_v2.authoring import compile_with_local_repair

    ir, plan = _director2()
    ir["shots"][0]["speech"][0]["voice_ref"] = "staff"
    with pytest.raises(SpatialIrError) as caught:
        compile_with_local_repair(ir, plan, lambda _: edit)
    assert caught.value.code == "LOCAL_REPAIR_REJECTED"
    assert ir["shots"][0]["speech"][0]["voice_ref"] == "staff"


def test_director2_does_not_repair_keyframe_boundary_by_moving_it():
    from step01_v2.authoring import compile_with_local_repair

    ir, plan = _director2()
    ir["shots"][0]["frames"]["samples"][0]["offset_ms"] = 3000
    with pytest.raises(SpatialIrError) as caught:
        compile_with_local_repair(ir, plan, lambda _: pytest.fail("must not edit timing"))
    assert caught.value.code == "KEYFRAME_OUTSIDE_SEGMENT"


def test_unlocated_available_state_is_bound_to_full_and_delta_revision():
    from shared.quality_gate import compute_script_revision, shot_semantic_digest
    from step01_script_gen.orchestrator.final_audit import _shot_semantic_digest

    ir, plan = _director2()
    ir["props"].append({"id": "new_asset", "label": "组件"})
    ir["initial"]["props"]["new_asset"] = {"state": "not_present"}
    a = compile_chapter(ir, plan)
    assert all(p["id"] != "new_asset" for p in a["shots"][0]["frame_prop_states"]["ff"])
    b = copy.deepcopy(a)
    b["shots"][0]["director_prop_availability"][0]["state"] = "unknown"
    assert compute_script_revision(a) != compute_script_revision(b)
    assert shot_semantic_digest(a["shots"][0]) != shot_semantic_digest(b["shots"][0])
    assert _shot_semantic_digest(a["shots"][0]) != _shot_semantic_digest(b["shots"][0])


def test_director_requires_a_frame_event_array_even_for_static_observations():
    ir, plan = _director2()
    ir["shots"][0]["frames"]["first"].pop("events")
    with pytest.raises(SpatialIrError) as error:
        compile_chapter(ir, plan)
    assert error.value.path == "shots[0].frames.first"


def test_director_state_delta_uses_before_during_after_and_is_bound_to_the_audit():
    from shared.quality_gate import compute_script_revision
    from step01_script_gen.audit import _DIRECTOR_STATE_RULE, _compact_script, build_audit_prompt
    from step01_script_gen.orchestrator.final_audit import _TIER1_BLOCKING_CODES, _shot_semantic_digest

    ir, plan = _director2()
    script = compile_chapter(ir, plan)
    first, second, _ = _compact_script(script)["shots"]
    assert first["director_state_delta"] == {"status": "unchanged", "changes": []}
    changes = second["director_state_delta"]["changes"]
    assert any(c["kind"] == "actor_location" and c["frame"] == "ff"
               and c["after"]["space_id"] == "station" for c in changes)
    assert any(c["kind"] == "prop_state" and c["before"] != c["after"] for c in changes)
    for flags in ({}, {"verify_only": True, "changed_shots": {2}}, {"audit_shot_indices": {2}}):
        request = build_audit_prompt("样例原文", plan, script, **flags)
        assert "账本无状态变化" in request
        assert '"director_state_delta"' in request
    codes = {"PROP_CONTINUITY", "SUBJECT_MISSING_FROM_LAYOUT", "FACT_MISSING"}
    assert codes <= _TIER1_BLOCKING_CODES and all(code in _DIRECTOR_STATE_RULE for code in codes)
    assert "STATE_CHAIN_CONFLICT" not in _DIRECTOR_STATE_RULE
    changed = copy.deepcopy(script)
    changed["shots"][1]["director_state_delta"] = {"status": "unchanged", "changes": []}
    assert compute_script_revision(script) != compute_script_revision(changed)
    assert _shot_semantic_digest(script["shots"][1]) != _shot_semantic_digest(changed["shots"][1])


def test_director_authoring_voice_estimate_reuses_planned_speech_estimator():
    from math import ceil

    from step01_script_gen.timecode import _estimate_duration
    from step01_v2.authoring import authoring_voice_index

    _, plan = _director2()
    for voice in authoring_voice_index(plan):
        assert voice["symbol_count"] == len(voice["text"])
        assert voice["estimated_full_duration_ms"] == ceil(_estimate_duration(voice["text"]) * 1000)


def test_director_bare_compile_never_calls_repair():
    from step01_v2.authoring import compile_with_local_repair

    ir, plan = _director2()
    ir["shots"][0]["speech"][0]["voice_ref"] = "staff"
    with pytest.raises(SpatialIrError) as error:
        compile_with_local_repair(ir, plan, lambda _: pytest.fail("repair not authorized"), limit=0)
    assert error.value.path == "shots[0].speech[0].voice_ref"


def test_director_structured_action_roundtrip_keeps_punctuation_and_time():
    from shared.quality_gate import compute_script_revision

    ir, plan = _director2()
    text = "他合上图册；灯光变暗。第二个人停在窗口。"
    ir["shots"][0]["segments"][0]["motion"] = text
    script = compile_chapter(ir, plan)
    loaded = json.loads(json.dumps(script, ensure_ascii=False))
    shot = loaded["shots"][0]
    expected = {"start": 0.0, "end": 3.0, "text": text}
    assert expected == build_motion_segments(shot)[0]
    assert text in shot["motion_desc"]
    legacy_reader = build_motion_segments({k: v for k, v in shot.items() if k != "motion_segments"})
    assert legacy_reader[0]["text"] != text

    before = compute_script_revision(loaded)
    shot["motion_segments"][0]["text"] = "变化后。"
    assert compute_script_revision(loaded) != before
    shot["motion_segments"][1]["start"] = 3.01
    with pytest.raises(ValueError, match="contiguous"):
        build_motion_segments(shot)


@pytest.mark.parametrize(("position", "expected_time"), [("early", 0.75), ("mid", 1.5), ("late", 2.25), (None, 1.5)])
def test_director_relative_positions_and_default_are_inside_segment(position, expected_time):
    ir, plan = _director2()
    sample = ir["shots"][0]["frames"]["samples"][0]
    del sample["offset_ms"]
    if position is not None:
        sample["position"] = position
    assert compile_chapter(ir, plan)["shots"][0]["keyframes"][0]["t_sec"] == expected_time


@pytest.mark.parametrize(("case", "code"), [
    ("unknown_position", "UNKNOWN_REFERENCE"), ("ambiguous", "INVALID_SEGMENT_POSITION"),
    ("one_millisecond", "KEYFRAME_SEGMENT_TOO_SHORT"), ("colliding_positions", "INVALID_TIME"),
])
def test_director_relative_positions_reject_unrepresentable_times(case, code):
    ir, plan = _director2()
    shot = ir["shots"][0]
    a, b = shot["frames"]["samples"]
    if case == "unknown_position":
        del a["offset_ms"]
        a["position"] = "end"
    elif case == "ambiguous":
        a["position"] = "late"
    elif case == "one_millisecond":
        del a["offset_ms"]
        a["position"] = "early"
        shot["segments"][0]["end_ms"] = 1
    elif case == "colliding_positions":
        del a["offset_ms"]
        del b["offset_ms"]
        a["position"] = b["position"] = "mid"
        b["segment_index"] = 0
    with pytest.raises(SpatialIrError) as caught:
        compile_chapter(ir, plan)
    assert caught.value.code == code


def test_director_time_enum_and_offscreen_contract_keep_dialogue_separate():
    from step01_script_gen.quality_issues import _offscreen_name_leak_issues

    ir, plan = _director2()
    script = compile_chapter(ir, plan)
    third = script["shots"][2]
    assert third["time_of_day"] == "day"
    assert "技术员丙" in third["narration_segment"]
    assert not _offscreen_name_leak_issues(script, third, 3)
    third["ff_desc"] += "技术员丙。"
    assert [f.code for f in _offscreen_name_leak_issues(script, third, 3)] == ["offscreen_character_name_leak"]
    ir["shots"][2]["visual"]["time_of_day"] = "雨后白天"
    with pytest.raises(SpatialIrError, match="Expected one of day"):
        compile_chapter(ir, plan)

def test_millisecond_end_survives_both_timeline_and_speech_gate():
    from step01_script_gen.timecode import write_timeline_from_durations

    ir, plan = _director2()
    shot = ir["shots"][0]
    shot["duration_ms"] = shot["segments"][-1]["end_ms"] = shot["speech"][0]["end_ms"] = 6034
    compiled = compile_chapter(ir, plan)
    write_timeline_from_durations(compiled)
    assert compiled["shots"][0]["duration_sec"] == compiled["shots"][0]["speech"]["windows"][0]["end_sec"] == 6.034
    assert compiled["timeline"][1]["start"] == 6.034
    assert not speech.gate_problems(compiled, plan=plan)[1]
    shot["speech"][0]["end_ms"] = 6035
    with pytest.raises(SpatialIrError) as caught:
        compile_chapter(ir, plan)
    assert caught.value.code == "INVALID_TIME"
    assert caught.value.path == "shots[0].speech[0].end_ms"


def test_compile_local_repair_splits_earlier_event_without_rewriting_it():
    from step01_v2.authoring import compile_with_local_repair

    ir, plan = _director2()
    frames = ir["shots"][0]["frames"]
    earlier = {"op": "set_prop", "prop_id": "folder", "to": {"state":"held","actor_id":"staff"},
               "basis": "接住文件夹"}
    later = {"op": "set_prop", "prop_id": "folder",
             "to": {"state":"placed","location":{"space_id":"hall","region_id":"counter"}}, "basis":"放在柜台"}
    frames["last"]["events"] += [earlier, later]
    with pytest.raises(SpatialIrError, match="one change"):
        compile_chapter(ir, plan)

    calls = []

    def suggest(packet):
        calls.append(packet)
        assert packet["earlier_event"] == earlier
        assert packet["later_event"] == later
        return {"path": packet["error"]["path"],
                "sample":{"segment_index":0,"position":"late",
                          "framing":{"space_id":"hall","coverage":"full"},"visual_note":"手持文件夹。"}}

    script, repaired = compile_with_local_repair(ir, plan, suggest, limit=1)
    assert len(calls) == 1
    assert len(ir["shots"][0]["frames"]["samples"]) == 2
    assert repaired["shots"][0]["frames"]["samples"][1]["events"] == [earlier]
    assert repaired["shots"][0]["frames"]["last"]["events"][-1] == later
    assert script["shots"][0]["frame_prop_states"]["lf"][0]["state"] == "placed"


def test_terminal_repair_rejects_derived_fields_and_unrelated_temporal_changes():
    from step01_v2.repair import DirectorRepair

    ir, plan = _director2()
    issue = {"shot_id":"1","code":"PROP_CONTINUITY","repair_targets":[{"shot_id":"1","field_path":"ff_desc"}]}
    for path in ("shots[0].frame_prop_states.ff", "shots[0].duration_ms", "shots[1].frames.first.visual_note"):
        repair = DirectorRepair(ir, plan, request_compile_patch=None,
                                request_audit_patch=lambda _: {"operations":[{"path":path,"value":"changed"}]})
        initial = repair.compile_initial()
        assert repair.repair_audit_candidate(initial, [issue], round_no=1) is None
        assert repair.source_for(initial) == ir
        assert repair.audit_calls == 1


def test_real_opt_in_commit_reaudits_only_changed_scope_and_binds_repaired_source(tmp_path):
    import os
    import subprocess
    import sys

    root = Path(__file__).resolve().parents[2]
    ir, plan = _director2()
    frames = ir["shots"][0]["frames"]
    for frame in (frames["first"], *frames["samples"], frames["last"]):
        frame["framing"] = {"space_id": "hall", "coverage": "full"}
    ir["shots"][0]["visual"]["prompt"] += " 技术员丙在画外。"
    ir["shots"][0]["visual"]["camera_movement"] = "远景转拐角后视点"
    (tmp_path / "trial.json").write_text(json.dumps([ir, plan], ensure_ascii=False), encoding="utf-8")
    env = dict(os.environ, PYTHONPATH=str(root), PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1",
               OUTPUT_BASE=str(tmp_path / "output"), BOOK_NAME=ir["identity"]["book_name"],
               NOVEL_NAME="isolated_phase2_repair", BOOK_INDEX="1", NOVEL_CHAPTER="1",
               HOOK_ENABLED="0", STEP01_AUDIT_ONLY="0", EPISODE_SPLIT_ENABLED="0",
               DURATION_MIN_SEC="12", DURATION_TARGET_MIN_SEC="15",
               DURATION_TARGET_MAX_SEC="22", DURATION_MAX_SEC="30",
               STEP01_LOG_PATH=str(tmp_path / "step01.log"), FORCE_REGEN="1")
    proc = subprocess.run([sys.executable, "-B", "-c", _REPAIR_CHILD], cwd=tmp_path,
                          env=env, capture_output=True, text=True, encoding="utf-8", timeout=90)
    assert proc.returncode == 0, proc.stdout[-4500:] + proc.stderr[-5000:]


_REPAIR_CHILD = """
import json
import socket
from pathlib import Path
from unittest.mock import patch
from step01_script_gen import audit, main
from step01_script_gen.orchestrator import runtime as rt
from step01_v2.repair import DirectorRepair
from step01_v2.handoff import build_bound_handoff

ir, plan = json.loads(Path("trial.json").read_text(encoding="utf-8"))
directory = Path(rt.CHAPTER_DIR).resolve()
assert directory.is_relative_to((Path.cwd() / "output").resolve())
directory.mkdir(parents=True, exist_ok=True)
calls = []

def offline(*args, **kwargs):
    raise AssertionError("Network forbidden")

def audit_stub(novel, plan, script, **kw):
    calls.append((bool(kw.get("verify_only")), kw.get("changed_shots")))
    assert script["shots"][0]["camera_movement"] == "远景转拐角后视点"
    assert script["shots"][0]["subtitle"] == "封条还在吗？"
    assert script["shots"][0]["narration_segment"] == '值班员甲：“封条还在吗？”'
    return audit.AuditResult("ok", [], "")

def response(packet):
    assert "shots[0].visual.prompt" in packet["allowed_updates"], packet
    assert all(p.startswith("shots[0].") for p in packet["allowed_updates"]), packet
    return {"operations": [{"path": "shots[0].visual.prompt",
                            "value": "[中景] 前厅的值班员面对柜台，窗边能看到门框。"}]}

repair = DirectorRepair(ir, plan, request_compile_patch=offline, request_audit_patch=response, audit_limit=1)
candidate = repair.compile_initial()
with patch.object(socket.socket, "connect", offline), patch.object(audit, "run_same_model_audit_with_status", audit_stub):
    saved, result = main._commit_step01_outputs(
        candidate, '值班员甲问：“封条还在吗？”技术员丙答：“在。”',
        plan=plan, bind_identity=True, prior_handoff_revision="", director_repair=repair)
assert result["status"] == "COMMITTED", (result["detail"], result.get("blocking"))
assert calls == [(False, None), (True, {"1"})], calls
assert result["audit_repair_rounds"] == repair.audit_calls == 1
assert repair.source_for(saved)["shots"][0]["visual"]["prompt"] != ir["shots"][0]["visual"]["prompt"]
assert result["revision"] == build_bound_handoff(repair.source_for(saved), plan, directory)["source_binding"]["script_revision"]
"""


def _role(shot, frame, name):
    return next(row for row in shot["frame_layouts"][frame] if row["name"] == name)


def test_director_exit_reenter_and_keep_carried_prop_ownership():
    ir, plan = _director2()
    ir["initial"]["props"]["tray"] = {"state":"held","actor_id":"guest"}
    ir["shots"][0]["frames"]["last"]["events"].append(
        {"op":"exit","actor_id":"guest","basis":"访客离开建筑，不再在场"})
    ir["shots"][2]["frames"]["last"]["events"].append(
        {"op":"enter","actor_id":"guest","to":{"space_id":"hall","region_id":"bench"},"basis":"访客返回前厅"})
    result = compile_chapter(ir,plan)
    a,b,c = result["shots"]
    ff = _role(a,"ff","访客乙")
    assert ff["presence"] == "present" and ff["visibility_reason"] == "outside_frame"
    assert _role(a,"lf","访客乙") == {"name":"访客乙","presence":"absent","on_screen":False}
    assert _role(b,"ff","访客乙")["presence"] == "absent"
    assert _role(c,"lf","访客乙")["on_screen"] is True
    assert any(t["from"] == "hall:bench" and t["to"] == "absent" for t in a["spatial_transitions"])
    assert any(t["from"] == "absent" and t["to"] == "hall:bench" for t in c["spatial_transitions"])
    assert not [x for x in spatial_contract_findings(result) if x["severity"] == "hard"]
    world = replay_world_state(result)
    assert not world["findings"]
    assert "访客乙" not in world["shots"]["2"]["ff"]["people"]
    assert world["shots"]["2"]["ff"]["props"]["tray"]["holder"] == "访客乙"
    assert not world["shots"]["2"]["ff"]["props"]["tray"]["space_id"]


@pytest.mark.parametrize("op,before", [("move","absent"),("exit","absent"),("enter","present")])
def test_director_invalid_presence_transition_fails_closed(op,before):
    ir, plan = _director2()
    if before == "absent":
        ir["initial"]["actors"]["guest"] = {"state":"absent"}
    event = {"op":op,"actor_id":"guest","basis":"访客走动"}
    if op != "exit":
        event["to"] = {"space_id":"hall","region_id":"bench"}
    ir["shots"][0]["frames"]["last"]["events"].append(event)
    with pytest.raises(SpatialIrError) as caught:
        compile_chapter(ir,plan)
    assert caught.value.code == "INVALID_ACTOR_LIFECYCLE"


def _moving_vehicle_trial():
    ir, plan = _director2()
    ir["scene_objects"] = [{"id":"van","name":"小客车","category":"vehicle","length_m":4.2,"width_m":1.7}]
    ir["spaces"].append({"id":"cabin","kind":"vehicle","scene_object":"van","regions":[{"id":"rear"}]})
    ir["initial"]["actors"]["guest"] = {"space_id":"cabin","region_id":"rear"}
    ir["initial"]["props"]["tray"] = {"state":"held","actor_id":"guest"}
    ir["initial"]["vehicle_locations"] = {"cabin":{"space_id":"hall","region_id":"bench"}}
    event = {"op":"move_vehicle","space_id":"cabin","to":{"space_id":"hall","region_id":"counter"},
             "basis":"车身沿通道移动，乘客仍坐后排"}
    ir["shots"][0]["frames"]["last"]["events"].append(event)
    return ir,plan


def test_director_move_vehicle_updates_exterior_not_cabin_occupants():
    ir,plan = _moving_vehicle_trial()
    script = compile_chapter(ir,plan)
    shot = script["shots"][0]
    assert shot["director_vehicle_locations"]["lf"]["cabin"] == {"space_id":"hall","region_id":"counter"}
    assert shot["frame_assets"]["ff"] == [] and shot["frame_assets"]["lf"] == ["cabin"]
    assert _role(shot,"ff","访客乙")["visibility_reason"] == "outside_frame"
    lf = _role(shot,"lf","访客乙")
    assert lf["presence"] == "present" and lf["support"] == {"id":"cabin","region_id":"rear"}
    assert lf["on_screen"] is False  # exterior framing doesn't claim interior visibility
    assert any(x["kind"]=="vehicle_location" for x in shot["director_state_delta"]["changes"])
    assert not any(t["name"] == "访客乙" for t in shot["spatial_transitions"])
    world = replay_world_state(script)
    assert not world["findings"]
    assert world["shots"]["1"]["lf"]["props"]["tray"]["space_id"] == "cabin"
    assert not [x for x in spatial_contract_findings(script) if x["severity"] == "hard"]


def test_director_first_vehicle_move_needs_explicit_origin_and_disallows_nested_vehicle():
    ir,plan = _moving_vehicle_trial()
    event = ir["shots"][0]["frames"]["last"]["events"][-1]
    del ir["initial"]["vehicle_locations"]
    with pytest.raises(SpatialIrError) as caught:
        compile_chapter(ir,plan)
    assert caught.value.code == "INVALID_VEHICLE_ORIGIN"
    event["from"]={"space_id":"hall","region_id":"bench"}
    compiled=compile_chapter(ir,plan)
    d=compiled["shots"][0]["director_state_delta"]["changes"][0]
    assert d["before"]==event["from"]
    event["to"]={"space_id":"cabin","region_id":"rear"}
    with pytest.raises(SpatialIrError) as caught:
        compile_chapter(ir,plan)
    assert caught.value.code == "INVALID_VEHICLE_LOCATION"



def test_director_projection_preserves_explicit_fields_and_fills_missing_defaults(monkeypatch):
    from step01_script_gen.orchestrator import finalize
    from step01_script_gen.director_projection import projection_drift

    ir, plan = _director2()
    ir["shots"][0]["visual"]["camera_movement"] = "远景转拐角后视点"
    candidate = compile_chapter(ir, plan)

    def forbidden(*args, **kwargs):
        pytest.fail("Legacy layout/prose writers must not receive Director output")

    monkeypatch.setattr(finalize, "apply_layer1_deterministic_sync", forbidden)
    projected, errors = finalize.project_for_commit(candidate)
    assert not errors, errors
    assert projected["shots"][0]["camera_movement"] == "远景转拐角后视点"
    assert not projection_drift(candidate, {key: val for key, val in projected.items()
                                            if key != "script_revision"}, allow_defaults=True)
    assert "camera_movement" not in candidate["shots"][1]
    assert projected["shots"][1]["camera_movement"]
    assert finalize.project_for_commit(projected) == (projected, [])


def test_director_subtitle_mismatch_remains_hard_without_repairing_text():
    from step01_script_gen.quality_issues import _speech_layout_sync_issues

    ir, plan = _director2()
    script = compile_chapter(ir, plan)
    assert not any(issue.code == "subtitle_narration_mismatch"
                   for issue in _speech_layout_sync_issues(script))
    for field in ("subtitle", "narration_segment"):
        altered = copy.deepcopy(script)
        altered["shots"][0][field] = "意外篡改"
        issues = _speech_layout_sync_issues(altered)
        assert any(issue.code == "subtitle_narration_mismatch" and issue.severity == "hard"
                   for issue in issues)


def test_director_pre_audit_cannot_adopt_legacy_healer(monkeypatch):
    from step01_script_gen import commit_gate

    ir, plan = _director2()
    script = compile_chapter(ir, plan)
    monkeypatch.setattr(commit_gate, "pre_audit_gate",
                        lambda *a, **kw: {"hard": [{"code": "subtitle_narration_mismatch"}]})

    def forbidden(*args, **kwargs):
        pytest.fail("Legacy healer must not run")

    verdict = commit_gate.heal_pre_audit_hard(script, runner=forbidden)
    assert verdict["status"] == "needs_llm_repair"
    assert verdict["script"] is None
    assert verdict["hard_after"] == verdict["hard_before"]


@pytest.mark.parametrize("ending", ["。", "；", ";"])
def test_director_motion_join_does_not_duplicate_existing_boundary(ending):
    from shared.motion_segments import format_motion_segments

    ir, plan = _director2()
    text = "合上图册" + ending
    ir["shots"][0]["segments"][0]["motion"] = text
    shot = compile_chapter(ir, plan)["shots"][0]
    segments = build_motion_segments(shot)
    assert segments[0] == {"start": 0.0, "end": 3.0, "text": text}
    assert text + "3-" in shot["motion_desc"]
    assert text + "3-" in format_motion_segments(segments)
    assert ending + "；" not in shot["motion_desc"]
    assert ending + "；" not in format_motion_segments(segments)


def test_director_motion_join_adds_separator_only_when_missing():
    ir, plan = _director2()
    ir["shots"][0]["segments"][0]["motion"] = "合上图册"
    shot = compile_chapter(ir, plan)["shots"][0]
    assert "合上图册；3-" in shot["motion_desc"]


def _same_region_crop_case():
    ir, plan = _director2()
    ir["initial"]["actors"]["guest"] = {"space_id": "hall", "region_id": "counter"}
    frame = ir["shots"][0]["frames"]["first"]
    frame["framing"] = copy.deepcopy(frame["framing"])
    frame["visual_note"] = "近景仅取值班员，访客乙在画幅右外。"
    frame["framing"]["visible_actor_ids"] = ["staff"]
    return ir, plan, frame


def test_explicit_crop_keeps_same_region_occupancy_without_legacy_whitelist():
    ir, plan, frame = _same_region_crop_case()
    before = compile_chapter(ir, plan)
    assert next(r for r in before["shots"][0]["frame_layouts"]["ff"] if r["name"] == "访客乙")["on_screen"]
    frame["framing"]["cropped_actors"] = [{"actor_id": "guest", "basis": "访客乙在画幅右外"}]
    after = compile_chapter(ir, plan)
    shot = after["shots"][0]
    row = next(r for r in shot["frame_layouts"]["ff"] if r["name"] == "访客乙")
    assert row["presence"] == "present" and row["on_screen"] is False
    assert row["support"] == {"id": "hall", "region_id": "counter"}
    assert shot["director_frame_views"]["ff"]["actor_crops"][0]["actor_id"] == "guest"
    assert shot["director_state_delta"] == before["shots"][0]["director_state_delta"]
    assert not [f for f in replay_world_state(after)["findings"] if f["code"] == "world_offscreen_inside_coverage"]
    damaged = copy.deepcopy(after)
    damaged["shots"][0]["director_frame_views"]["ff"]["actor_crops"][0]["basis"] = "伪造无依据"
    assert any(f["code"] == "world_offscreen_inside_coverage" for f in replay_world_state(damaged)["findings"])


@pytest.mark.parametrize("damage", ["basis", "full", "visible", "duplicate", "outside", "absent"])
def test_explicit_crop_rejects_unproven_or_conflicting_actor(damage):
    ir, plan, frame = _same_region_crop_case()
    crop = {"actor_id": "guest", "basis": "访客乙在画幅右外"}
    frame["framing"]["cropped_actors"] = [crop]
    if damage == "basis":
        crop["basis"] = "没有在本帧描述中的依据"
    elif damage == "full":
        frame["framing"] = {"space_id": "hall", "coverage": "full", "cropped_actors": [crop]}
    elif damage == "visible":
        frame["framing"]["visible_actor_ids"].append("guest")
    elif damage == "duplicate":
        frame["framing"]["cropped_actors"].append(dict(crop))
    elif damage == "outside":
        ir["initial"]["actors"]["guest"]["region_id"] = "bench"
    elif damage == "absent":
        ir["initial"]["actors"]["guest"] = {"state": "absent"}
    with pytest.raises(SpatialIrError) as exc:
        compile_chapter(ir, plan)
    assert exc.value.code == "INVALID_ACTOR_CROP"


def test_explicit_crop_cannot_hide_a_visible_speaker():
    ir, plan, _ = _same_region_crop_case()
    target = ir["shots"][0]["frames"]["samples"][1]
    target["framing"] = {"space_id": "hall", "coverage": "partial", "included_regions": ["counter"],
        "regions_complete": True, "cropped_actors": [{"actor_id": "staff", "basis": "值班员在画幅外"}]}
    target["visual_note"] = "值班员在画幅外"
    with pytest.raises(SpatialIrError) as exc:
        compile_chapter(ir, plan)
    assert exc.value.code == "SPEAKER_VISIBILITY_CONFLICT"


def _unestablished_preview_case():
    ir, plan = _director2()
    ir["initial"]["actors"]["guest"] = {"state": "unestablished"}
    ir["shots"][1]["frames"]["first"]["events"].append({
        "op": "establish", "actor_id": "guest", "to": {"space_id": "station", "region_id": "table"},
        "basis": "源文已在桌边", "placement": {"mode": "established_after_cut", "evidence": [{"test": True}]}})
    return ir, plan


def test_unestablished_preview_never_fakes_absence_or_arrival_and_native_still_rejects():
    from step01_v2.compiler import _project, _replay, replay_entry_state

    ir, plan = _unestablished_preview_case()
    with pytest.raises(SpatialIrError):
        compile_chapter(ir, plan)  # No independent review integration yet.
    ledger = _replay(ir, chapter=True, _placement_preview=True)
    assert ledger.shots[0].frames[0].view_of_actor("guest") == "unknown"
    assert ledger.shots[1].frames[0].view_of_actor("guest") == "on_screen"
    projected = _project(ledger, expose_state_delta=True)
    row = next(x for x in projected["shots"][0]["frame_layouts"]["ff"] if x["name"] == "访客乙")
    assert row == {"name": "访客乙", "presence": "unknown", "on_screen": False}
    change = next(x for x in projected["shots"][1]["director_state_delta"]["changes"] if x["id"] == "guest")
    assert change["before"] == {"state": "unestablished"} and change["after"] == {"space_id": "station", "region_id": "table"}
    assert not any(x["name"] == "访客乙" for x in projected["shots"][1]["spatial_transitions"])
    assert replay_entry_state(ir, 1, _placement_preview=True)["actors"]["guest"] == {"state": "unestablished"}
    assert replay_entry_state(ir, 2, _placement_preview=True)["actors"]["guest"] == change["after"]
    assert not replay_world_state(projected)["findings"]


@pytest.mark.parametrize("damage", ["enter", "move", "exit", "absent", "visible", "crop", "held", "late", "result_absent"])
def test_unestablished_preview_must_not_be_treated_as_absent_or_present(damage):
    from step01_v2.compiler import _replay

    ir, _ = _unestablished_preview_case()
    shot = ir["shots"][1]
    event = shot["frames"]["first"]["events"][-1]
    ff = ir["shots"][0]["frames"]["first"]
    if damage in ("enter", "move", "exit"):
        event["op"] = damage
        event.pop("placement")
        if damage == "exit":
            event.pop("to")
    elif damage == "absent":
        ir["initial"]["actors"]["guest"] = {"state": "absent"}
    elif damage == "visible":
        ff["framing"]["visible_actor_ids"] = ["guest"]
    elif damage == "crop":
        ff["framing"]["cropped_actors"] = [{"actor_id": "guest", "basis": "在画幅外"}]
        ff["visual_note"] = "在画幅外"
    elif damage == "held":
        ir["initial"]["props"]["folder"] = {"state": "held", "actor_id": "guest"}
    elif damage == "late":
        shot["frames"]["first"]["events"].pop()
        shot["frames"]["last"]["events"].append(event)
    elif damage == "result_absent":
        ff["intent"] = {"result_states": [{"actor_id": "guest", "absent": True}]}
    with pytest.raises(SpatialIrError):
        _replay(ir, chapter=True, _placement_preview=True)


def test_placement_packets_are_derived_from_replay_not_model_supplied_before():
    from step01_v2.source_placement import placement_review_packets

    ir, plan = _unestablished_preview_case()
    novel = "初始情况。后来访客乙已经坐在设备室桌边。"
    excerpt = "后来访客乙已经坐在设备室桌边。"
    start = novel.index(excerpt)
    import hashlib
    voice = {"lock": {"source_revision": hashlib.sha256(novel.encode()).hexdigest(),
                      "facts": [{"uid": "F2", "sources": [{"start": start, "end": len(novel)}]}]}}
    plan["voice_contract"] = voice
    plan["lightweight_plan"] = {"route": "two_stage_v2", "voice_lock_sha256": plan_digest(voice)}
    plan["fact_locks"] = {"f02": {"evidence_spans": [excerpt]}}
    plan["shot_beats"][1] = "节拍：在桌边｜原文依据：" + excerpt + "｜载体：画面"
    ir["plan_sha256"] = plan_digest(plan)
    ir["shots"][1]["frames"]["first"]["events"][-1]["placement"]["evidence"] = [
        {"fact_id": "f02", "lock_fact_id": "F2", "beat_ref": 2, "start": start,
         "end": len(novel), "excerpt": excerpt}]
    packet, = placement_review_packets(ir, plan, novel)
    assert packet["before"] == {"state": "unestablished"}
    assert packet["event"]["op"] == "establish"
    assert packet["event"]["actor_id"] == "guest"
    ir["initial"]["actors"]["guest"] = {"state": "absent"}
    with pytest.raises(SpatialIrError):
        placement_review_packets(ir, plan, novel)


def _habitual_preview_case():
    ir, plan = _director2()
    # Second shot illustrates the everyday work in a different room. None of
    # its actor, prop, or vehicle events may change the actual present state.
    first = ir["shots"][1]["frames"]["first"]
    local = copy.deepcopy(ir["initial"])
    local["actors"]["staff"] = {"space_id": "station", "region_id": "door"}
    local["actors"]["guest"] = {"state": "absent"}
    first["events"] = []
    ir["shots"][1]["timeline"] = "daily"
    ir["shots"][2]["frames"]["first"]["events"] = []
    ir["illustrations"] = [{"id": "daily", "initial": local, "evidence": [{"test": True}]}]
    return ir, plan


def test_habitual_illustration_preview_never_overwrites_present_ledger():
    from step01_v2.compiler import _project, _replay, replay_entry_state

    ir, plan = _habitual_preview_case()
    with pytest.raises(SpatialIrError):
        compile_chapter(ir, plan)
    ledger = _replay(ir, chapter=True, _placement_preview=True)
    assert ledger.shots[1].presentation_kind == "habitual_illustration"
    assert ledger.shots[1].frames[-1].props["folder"].state == "placed"
    assert ledger.shots[1].frames[-1].actors["guest"] is None
    assert ledger.shots[2].frames[0].props == ledger.shots[0].frames[-1].props
    assert ledger.shots[2].frames[0].actors == ledger.shots[0].frames[-1].actors
    assert replay_entry_state(ir, 2, _placement_preview=True)["actors"] == ir["initial"]["actors"]
    # Native legacy projection remains unavailable until the typed timeline
    # consumer and independent semantic receipt have been integrated.
    with pytest.raises(SpatialIrError):
        _project(ledger)


@pytest.mark.parametrize("damage", ["first", "terminal", "duplicate", "empty_evidence", "return_event"])
def test_habitual_illustration_preview_requires_bounded_isolated_lane(damage):
    from step01_v2.compiler import _replay

    ir, _ = _habitual_preview_case()
    if damage == "first":
        ir["shots"][0]["timeline"] = "daily"
    elif damage == "terminal":
        ir["shots"][2]["timeline"] = "daily"
    elif damage == "duplicate":
        ir["flashbacks"] = [{"id": "daily", "initial": copy.deepcopy(ir["initial"])}]
    elif damage == "empty_evidence":
        ir["illustrations"][0]["evidence"] = []
    elif damage == "return_event":
        ir["shots"][2]["frames"]["first"]["events"] = [{"op": "exit", "actor_id": "guest", "basis": "虚构离场"}]
    with pytest.raises(SpatialIrError):
        _replay(ir, chapter=True, _placement_preview=True)


def test_habitual_illustration_packet_requires_exact_beat_and_positive_independent_decision():
    import hashlib
    from step01_v2.source_placement import illustration_review_packets, verify_illustration_review

    ir, plan = _habitual_preview_case()
    novel = "平时值班员独自在设备室工作。今日设备室另有人围桌。"
    excerpt = "平时值班员独自在设备室工作。"
    voice = {"lock": {"source_revision": hashlib.sha256(novel.encode()).hexdigest(),
                      "facts": [{"uid": "F1", "sources": [{"start": 0, "end": len(excerpt)}]}]}}
    plan["voice_contract"] = voice
    plan["lightweight_plan"] = {"route": "two_stage_v2", "voice_lock_sha256": plan_digest(voice)}
    plan["fact_locks"] = {"f01": {"evidence_spans": [excerpt]}}
    plan["shot_beats"][1] = "节拍：惯常工作｜原文依据：" + excerpt + "｜载体：画面"
    ir["plan_sha256"] = plan_digest(plan)
    evidence = {"fact_id": "f01", "lock_fact_id": "F1", "beat_ref": 2,
                "start": 0, "end": len(excerpt), "excerpt": excerpt}
    ir["illustrations"][0]["evidence"] = [evidence]
    packet, = illustration_review_packets(ir, plan, novel)
    assert packet["shot_indices"] == [1] and packet["beat_refs"] == [2]
    response = {"packet_sha256": packet["packet_sha256"], "habitual_exposition_supported": True,
                "no_present_state_claim": True, "no_required_present_action_omitted": True}
    assert verify_illustration_review(packet, response) == response
    response["no_present_state_claim"] = False
    with pytest.raises(SpatialIrError):
        verify_illustration_review(packet, response)
    ir["shots"][1]["beat_refs"].append(3)
    with pytest.raises(SpatialIrError):
        illustration_review_packets(ir, plan, novel)  # Not all depicted beats have evidence.
    ir["shots"][1]["beat_refs"] = [2]
    evidence["beat_ref"] = 1
    with pytest.raises(SpatialIrError):
        illustration_review_packets(ir, plan, novel)


@pytest.mark.parametrize("damage", [None, "duplicate", "wrong_phase", "truncated", "body", "prompt",
                                    "missing", "negative", "extra", "changed_candidate", "wrong_path"])
def test_independent_review_archive_binds_exact_candidate(tmp_path, damage):
    import hashlib
    from types import SimpleNamespace
    from shared import call_ledger
    from step01_v2.source_placement_review import (
        build_review_batch, review_prompt, read_review_archive, REVIEW_SCHEMA, REVIEW_PHASE, SYSTEM,
    )

    ir, plan = _habitual_preview_case()
    novel = "平时值班员独自在设备室工作。今日设备室另有人围桌。"
    excerpt = "平时值班员独自在设备室工作。"
    voice = {"lock": {"source_revision": hashlib.sha256(novel.encode()).hexdigest(),
                      "facts": [{"uid": "F1", "sources": [{"start": 0, "end": len(excerpt)}]}]}}
    plan["voice_contract"] = voice
    plan["lightweight_plan"] = {"route": "two_stage_v2", "voice_lock_sha256": plan_digest(voice)}
    plan["fact_locks"] = {"f01": {"evidence_spans": [excerpt]}}
    plan["shot_beats"][1] = "节拍：惯常工作｜原文依据：" + excerpt + "｜载体：画面"
    ir["plan_sha256"] = plan_digest(plan)
    ir["illustrations"][0]["evidence"] = [{"fact_id": "f01", "lock_fact_id": "F1", "beat_ref": 2,
                                            "start": 0, "end": len(excerpt), "excerpt": excerpt}]
    batch = build_review_batch(ir, plan, novel)
    response = {"batch_sha256": batch["batch_sha256"], "initial_unestablished_supported": True,
                "decisions": [{"packet_sha256": batch["packets"][0]["packet_sha256"],
                               "habitual_exposition_supported": True, "no_present_state_claim": True,
                               "no_required_present_action_omitted": True}]}
    if damage == "missing":
        response["decisions"] = []
    elif damage == "negative":
        response["decisions"][0]["no_present_state_claim"] = False
    elif damage == "extra":
        response["decisions"].append(copy.deepcopy(response["decisions"][0]))
    req = SimpleNamespace(system_prompt=SYSTEM, user_prompt=review_prompt(batch, ir, novel),
                          json_schema={"name": REVIEW_SCHEMA}, model="fixture", purpose="test")
    res = SimpleNamespace(text=json.dumps(response, ensure_ascii=False), success=True,
                          truncated=damage == "truncated", error="", finish_reason="stop", usage={})
    ledger = tmp_path / "step01_calls.jsonl"
    old = call_ledger.ledger_path()
    try:
        call_ledger.set_ledger_path(ledger)
        with call_ledger.call_phase("wrong" if damage == "wrong_phase" else REVIEW_PHASE):
            call_ledger.record_call("fixture", req, res, elapsed_ms=1, call_id="fixture123")
    finally:
        call_ledger.set_ledger_path(old)
    body = tmp_path / "step01_call_bodies" / "fixture123.txt"
    sent = tmp_path / "step01_call_bodies" / "fixture123.prompt.txt"
    assert sent.is_file()
    if damage == "duplicate":
        ledger.write_text(ledger.read_text(encoding="utf-8") * 2, encoding="utf-8")
    elif damage == "body":
        body.write_text("{}", encoding="utf-8")
    elif damage == "prompt":
        sent.write_text("forged", encoding="utf-8")
    elif damage == "changed_candidate":
        ir["illustrations"][0]["evidence"][0]["excerpt"] += "假"
    elif damage == "wrong_path":
        row = json.loads(ledger.read_text(encoding="utf-8"))
        row["response_path"] = str(sent)
        ledger.write_text(json.dumps(row), encoding="utf-8")
    if damage:
        with pytest.raises(SpatialIrError):
            read_review_archive(ledger, "fixture123", batch, ir, novel)
    else:
        receipt = read_review_archive(ledger, "fixture123", batch, ir, novel)
        assert receipt["batch_sha256"] == batch["batch_sha256"]
        assert receipt["call_id"] == "fixture123"
        from step01_v2.native_placement import verify_projection_receipt
        from step01_v2.source_placement_review import reviewed_projection_context

        context = reviewed_projection_context(ir, plan, novel, ledger, "fixture123")
        assert verify_projection_receipt(ir, plan, novel, ledger=ledger, receipt=context) == context
        for bogus in (None, {**context, "call_id": "fakecall"},
                      {**context, "response_sha1": "0" * 40},
                      {**context, "ledger": str(ledger)}):
            with pytest.raises(SpatialIrError):
                verify_projection_receipt(ir, plan, novel, ledger=ledger, receipt=bogus)
        with pytest.raises(SpatialIrError):
            verify_projection_receipt(ir, plan, novel + "假", ledger=ledger, receipt=context)
        with pytest.raises(SpatialIrError):
            verify_projection_receipt({}, plan, novel, ledger=ledger, receipt=context)
        assert verify_projection_receipt({}, plan, novel, ledger=ledger, receipt=None) is None
        from step01_v2.native_placement import PlacementReviewArchive, compile_archive_bound
        archive = PlacementReviewArchive(novel, ledger)
        assert archive.context(ir, plan) == context
        assert archive.context(ir, plan, receipt=context) == context
        with pytest.raises(SpatialIrError):
            archive.context(ir, plan, receipt=None)
        changed = copy.deepcopy(ir)
        changed["shots"][1]["visual"]["prompt"] += " altered"
        with pytest.raises(SpatialIrError):
            archive.context(changed, plan)
        # Extra successful indexed row for the same request is ambiguous for
        # automatic discovery, while an explicit valid call ID remains exact.
        row = json.loads(ledger.read_text(encoding="utf8"))
        with ledger.open("a", encoding="utf8") as out:
            out.write(json.dumps({**row, "call_id": "fixture456"}) + "\n")
        with pytest.raises(SpatialIrError):
            archive.context(ir, plan)
        assert archive.context(ir, plan, receipt=context) == context
        # Without a trusted archive, even a genuine receipt cannot enable compile.
        with pytest.raises(SpatialIrError):
            compile_archive_bound(ir, plan, receipt=context)
        body.write_text("{}", encoding="utf8")
        with pytest.raises(SpatialIrError):
            archive.context(ir, plan, receipt=context)



def test_reviewed_habitual_projection_resumes_actual_present_tail():
    from shared.director_timeline import FIELD, REVIEW_FIELD, reviewed_illustration_contexts
    from shared.quality_gate import compute_script_revision
    from step01_script_gen.constraints.world_state import present_timeline_shot_positions, replay_world_state
    from step01_v2.compiler import _project, _replay

    ir, _ = _habitual_preview_case()
    ledger = _replay(ir, chapter=True, _placement_preview=True)
    packet_sha = "a" * 64
    script = _project(ledger, expose_state_delta=True, _reviewed_illustrations={"daily": packet_sha})
    # Deliberately synthetic test receipt. Production must build this field from
    # actual archive, not accept an author-supplied record.
    script["step01_v2_source_sha256"] = plan_digest(ir)
    script[REVIEW_FIELD] = {"schema": "step01.source_placement_projection.v1",
                            "ir_sha256": plan_digest(ir), "batch_sha256": "b" * 64,
                            "call_id": "fixture", "prompt_sha256": "c" * 64,
                            "response_sha1": "d" * 40, "illustrations": {"daily": packet_sha}}
    assert reviewed_illustration_contexts(script) == {2: "enter", 3: "return"}
    assert list(present_timeline_shot_positions(script["shots"], script=script)) == [0, 2]
    report = replay_world_state(script)
    assert not report["findings"], report["findings"]
    assert report["shots"]["3"]["ff"]["people"] == report["shots"]["1"]["lf"]["people"]
    assert report["shots"]["3"]["ff"]["props"] == report["shots"]["1"]["lf"]["props"]
    assert report["shots"]["2"]["lf"]["props"]["folder"]["state"] == "placed"
    assert report["shots"]["3"]["ff"]["props"]["folder"]["state"] == "held"
    base_rev = compute_script_revision(script)
    script["shots"][1]["spatial_continuity"][FIELD]["packet_sha256"] = "f" * 64
    assert compute_script_revision(script) != base_rev
    assert any(row["severity"] == "hard" for row in replay_world_state(script)["findings"])
    with pytest.raises(ValueError):
        list(present_timeline_shot_positions(script["shots"], script=script))


@pytest.mark.parametrize("damage", [None, "spoken", "inner", "flashback", "on_screen", "sync", "gap", "wrong_beat", "nonadjacent"])
def test_frozen_narration_bridge_is_only_for_habitual_non_diegetic_contiguous_voice(damage):
    from step01_v2.chapter import _habitual_narration_cut

    def window(a, b):
        return {"voice_ref": "N1", "text_span": [a, b], "speaker_visibility": "off_screen",
                "mouth_visibility": "out_of_frame", "sync_requirement": "none"}
    source = {"illustrations": [{"id": "daily"}], "shots": [
        {"timeline": "present", "beat_refs": [1], "speech": []},
        {"timeline": "daily", "beat_refs": [2], "speech": [window(0, 2)]},
        {"timeline": "present", "beat_refs": [2], "speech": [window(2, 4)]}]}
    voice = {"kind": "narration", "delivery": "narration", "speaker_name": "", "beats": [2], "text": "甲乙丙丁"}
    if damage in ("spoken", "inner"):
        voice["delivery"] = "spoken" if damage == "spoken" else "inner_monologue"
    elif damage == "flashback":
        source["illustrations"] = []
    elif damage == "on_screen":
        source["shots"][1]["speech"][0]["speaker_visibility"] = "on_screen"
    elif damage == "sync":
        source["shots"][1]["speech"][0]["sync_requirement"] = "required"
    elif damage == "gap":
        source["shots"][1]["speech"][0]["text_span"] = [0, 1]
    elif damage == "wrong_beat":
        source["shots"][1]["beat_refs"] = [1]
    elif damage == "nonadjacent":
        source["shots"].insert(2, {"timeline": "daily", "beat_refs": [2], "speech": []})
    assert _habitual_narration_cut(source, "N1", voice, {"daily", "present"}) is (damage is None)


def test_native_placement_detection_preserves_legacy_frame_protocol():
    from step01_v2.native_placement import requires_placement_review
    v1, _ = _trial()
    v2, _ = _director2()
    assert not requires_placement_review(v1)
    assert not requires_placement_review(v2)
    v2["initial"]["actors"]["a"] = {"state": "unestablished"}
    assert requires_placement_review(v2)
    v2, _ = _director2()
    v2["shots"][0]["frames"]["first"]["events"] = [{"op": "establish"}]
    assert requires_placement_review(v2)


def _reviewed_return_case():
    import hashlib
    ir, plan = _habitual_preview_case()
    habitual = "平时值班员独自在设备室工作。"
    current = "今日值班员已站在前厅长椅旁。"
    novel = habitual + current
    voice = {"lock": {"source_revision": hashlib.sha256(novel.encode()).hexdigest(),
                      "facts": [{"uid": "F1", "sources": [{"start": 0, "end": len(habitual)}]},
                                {"uid": "F2", "sources": [{"start": len(habitual), "end": len(novel)}]}]}}
    plan["voice_contract"] = voice
    plan["lightweight_plan"] = {"route": "two_stage_v2", "voice_lock_sha256": plan_digest(voice)}
    plan["fact_locks"] = {"f01": {"evidence_spans": [habitual]}, "f02": {"evidence_spans": [current]}}
    plan["shot_beats"][1] = "节拍：惯常工作｜原文依据：" + habitual + "｜载体：画面"
    plan["shot_beats"][2] = "节拍：今日观察｜原文依据：" + current + "｜载体：画面"
    ir["plan_sha256"] = plan_digest(plan)
    ir["illustrations"][0]["evidence"] = [{"fact_id": "f01", "lock_fact_id": "F1", "beat_ref": 2,
                                            "start": 0, "end": len(habitual), "excerpt": habitual}]
    ir["shots"][2]["frames"]["first"]["events"] = [{
        "op": "move", "actor_id": "staff", "to": {"space_id": "hall", "region_id": "bench"},
        "basis": current, "placement": {"mode": "established_after_cut", "evidence": [
            {"fact_id": "f02", "lock_fact_id": "F2", "beat_ref": 3, "start": len(habitual),
             "end": len(novel), "excerpt": current}]}}]
    return ir, plan, novel


def test_habitual_return_placement_uses_saved_present_for_packet_replay_and_transition():
    from step01_v2.compiler import _replay, _project, replay_entry_state
    from step01_v2.source_placement import placement_review_packets, build_placement_review_packet
    from shared.director_timeline import REVIEW_FIELD, reviewed_return_predecessors
    from shared.spatial_contract import verified_spatial_transition_indexes

    ir, plan, novel = _reviewed_return_case()
    packet, = placement_review_packets(ir, plan, novel)
    assert packet["before"] == {"space_id": "hall", "region_id": "counter"}
    assert packet["return_boundary"] == {"lane": "daily", "playback_predecessor_index": 1,
                                         "state_predecessor_index": 0,
                                         "present_tail_sha256": plan_digest(replay_entry_state(
                                             ir, 2, _placement_preview=True))}
    ledger = _replay(ir, chapter=True, _placement_preview=True)
    assert ledger.shots[1].frames[-1].actors["staff"].space_id == "station"
    assert ledger.shots[2].frames[0].actors["staff"].region_id == "bench"
    assert ledger.shots[2].frames[0].props["folder"].state == "held"
    with pytest.raises(SpatialIrError):
        build_placement_review_packet(ir, plan, novel, shot_index=2, event_index=0,
                                      before={"space_id": "station", "region_id": "door"})
    with pytest.raises(SpatialIrError):
        compile_chapter(ir, plan)
    script = _project(ledger, expose_state_delta=True, _reviewed_illustrations={"daily": "a" * 64})
    script["step01_v2_source_sha256"] = plan_digest(ir)
    script[REVIEW_FIELD] = {"schema": "step01.source_placement_projection.v1",
                            "ir_sha256": plan_digest(ir), "batch_sha256": "b" * 64,
                            "call_id": "fixture", "prompt_sha256": "c" * 64,
                            "response_sha1": "d" * 40, "illustrations": {"daily": "a" * 64}}
    assert reviewed_return_predecessors(script) == {3: 1}
    assert not [row for row in spatial_contract_findings(script) if row["severity"] == "hard"], spatial_contract_findings(script)
    assert verified_spatial_transition_indexes(script)[3] == {0}
    assert not replay_world_state(script)["findings"], replay_world_state(script)["findings"]
    delta = script["shots"][2]["director_state_delta"]["changes"]
    assert len(delta) == 1 and delta[0]["before"] == packet["before"]
    assert delta[0]["after"] == packet["event"]["to"]
    script[REVIEW_FIELD]["illustrations"]["daily"] = "f" * 64
    assert any(row["severity"] == "hard" for row in spatial_contract_findings(script))
    assert 3 not in verified_spatial_transition_indexes(script)


@pytest.mark.parametrize("damage", ["ordinary_move", "establish", "prop", "mixed", "historical"])
def test_habitual_return_never_grants_general_boundary_events(damage):
    from step01_v2.compiler import _replay
    from step01_v2.source_placement import placement_review_packets
    ir, plan, novel = _reviewed_return_case()
    events = ir["shots"][2]["frames"]["first"]["events"]
    if damage == "ordinary_move":
        events[0].pop("placement")
    elif damage == "establish":
        ir["initial"]["actors"]["staff"] = {"state": "unestablished"}
        events[0]["op"] = "establish"
    elif damage == "prop":
        events[0] = {"op": "set_prop", "prop_id": "folder", "basis": "另作改变",
                     "to": {"state": "not_present"}}
    elif damage == "mixed":
        events.append({"op": "exit", "actor_id": "guest", "basis": "普通离场"})
    elif damage == "historical":
        lane = ir.pop("illustrations")[0]
        lane.pop("evidence")
        ir["flashbacks"] = [lane]
    with pytest.raises(SpatialIrError):
        _replay(ir, chapter=True, _placement_preview=True)
    with pytest.raises(SpatialIrError):
        placement_review_packets(ir, plan, novel)
