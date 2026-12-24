"""Plan-bound Director handoffs: omitted evidence blocks the actual commit."""
import copy
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest
from test_mixed_space_handoff import _transfer

from shared.plan_cache import plan_digest
from step01_v2.chapter import compile_chapter
from step01_v2.compiler import SpatialIrError
from step01_v2.handoff_evidence import required_handoff_findings
from step01_v2.repair import DirectorRepair


def _required_trial():
    valid, plan = _transfer()
    shot = valid["shots"][0]
    plan["required_handoffs"] = [{**shot.pop("handoffs")[0], "beat_ref": shot["beat_refs"][0]}]
    valid["plan_sha256"] = plan_digest(plan)
    # This trial ends in continued custody. Placement has its own explicit
    # positive/negative cases below rather than inheriting an unbound action.
    events = valid["shots"][1]["frames"]["last"]["events"]
    events[:] = [row for row in events if row.get("prop_id") != "folder"]
    return valid, plan


def _without_witness(mode):
    valid, plan = _required_trial()
    candidate = copy.deepcopy(valid)
    f = candidate["shots"][0]["frames"]
    ops = []
    for token, frame in [("first", f["first"]), ("samples[0]", f["samples"][0]), ("last", f["last"])]:
        marks = frame.pop("handoff_marks")
        ops.append({"path": f"shots[0].frames.{token}.handoff_marks", "value": marks})
    if mode == "remove_transfer":
        ops.append({"path": "shots[0].frames.last.events", "value": f["last"]["events"][:]})
        f["last"]["events"] = [row for row in f["last"]["events"] if row.get("prop_id") != "folder"]
    return candidate, plan, {"operations": ops}, valid


def test_registered_goal_cannot_disappear_when_author_omits_it():
    ir, plan, _, valid = _without_witness("keep_transfer")
    pending = compile_chapter(ir, plan)
    missing, = required_handoff_findings(pending)
    assert missing["code"] == "DIRECTOR_REQUIRED_HANDOFF_UNPROVEN"
    assert missing["entity_id"] == "handoff"
    assert missing["repair_targets"] == [{"shot_id": "1", "field_path": "director_required_handoffs[0]"}]
    assert "director_handoffs" not in pending["shots"][0]
    assert not list(required_handoff_findings(compile_chapter(valid, plan)))
    # A corresponding author goal still cannot contradict the frozen counterpart.
    invented = {k: copy.deepcopy(v) for k, v in plan["required_handoffs"][0].items() if k != "beat_ref"}
    invented["reach"]["receiver"]["region_id"] = "bench"
    ir["shots"][0]["handoffs"] = [invented]
    with pytest.raises(SpatialIrError) as err:
        compile_chapter(ir, plan)
    assert err.value.code == "HANDOFF_GOAL_DRIFT"


def test_repair_authority_never_accepts_a_drifted_projected_handoff_goal():
    ir, plan, _, _ = _without_witness("remove_transfer")
    session = DirectorRepair(ir, plan, request_compile_patch=pytest.fail,
                             request_audit_patch=lambda _: pytest.fail("Unverified target must not be sent"))
    authoritative = session.compile_initial()
    drifted = copy.deepcopy(authoritative)
    goal, = drifted["shots"][0]["director_required_handoffs"]
    goal["prop_id"] = "tray"
    findings = list(required_handoff_findings(drifted))
    assert findings and session.repair_audit_candidate(drifted, findings, round_no=1) is None
    assert session.last_rejection == "no_executable_audit_targets"
    assert session.audit_calls == 0
    assert session.source_for(authoritative) == ir


def test_required_beat_cannot_be_dropped_or_made_ambiguous():
    ir, plan, _, _ = _without_witness("keep_transfer")
    ir["shots"][1]["beat_refs"].append(ir["shots"][0]["beat_refs"][0])
    with pytest.raises(SpatialIrError) as err:
        compile_chapter(ir, plan)
    assert err.value.code == "HANDOFF_BEAT_NOT_UNIQUE"


def _staging_trial():
    ir, plan, reply, valid = _without_witness("remove_transfer")
    goal = plan["required_handoffs"][0]
    holder = {"state": "held", "actor_id": goal["receiver_id"]}
    for source in (ir, valid):
        source["initial"]["props"]["tray"] = holder
        source["props"].append({"id": "unrelated", "label": "独立物件"})
        source["initial"]["props"]["unrelated"] = {"state": "unknown"}
    frames = valid["shots"][0]["frames"]
    release_events = frames["last"]["events"][:]
    frames["last"]["events"].clear()
    release_marks = frames["last"].pop("handoff_marks")
    frames["samples"][1].update(events=release_events, handoff_marks=release_marks)
    ops = [op for op in reply["operations"] if ".last." not in op["path"]]
    ops.extend({"path": f"shots[0].frames.samples[1].{leaf}", "value": value}
               for leaf, value in (("events", release_events), ("handoff_marks", release_marks)))
    for index, segment, offset, note, to in [
        (0, 0, 750, "先将手里的托盘放稳在桌面。", {"state": "placed", "location": goal["reach"]["receiver"]}),
        (3, 1, 2250, "交接完毕后稳住文件袋，再拿回托盘。", holder),
    ]:
        frame = {"segment_index": segment, "offset_ms": offset, "framing": frames["first"]["framing"],
                 "visual_note": note, "events": [{"op": "set_prop", "prop_id": "tray", "basis": note, "to": to}]}
        frames["samples"].insert(index, frame)
        ops.append({"path": "shots[0].frames.samples", "insert": index, "value": frame})
    return ir, plan, {"operations": ops}, valid


@pytest.mark.parametrize(("mutation", "code"), [
    ("add_unrelated", "UNAUTHORIZED_EVENT_CHANGE"),
    ("wrong_place", "UNAUTHORIZED_HANDOFF_STAGING"),
    ("wrong_holder", "UNAUTHORIZED_HANDOFF_STAGING"),
    ("unreachable_pickup", "UNAUTHORIZED_HANDOFF_STAGING"),
    ("restore_at_release", "UNAUTHORIZED_HANDOFF_STAGING"),
    ("no_restore", "UNAUTHORIZED_HANDOFF_STAGING"),
    ("authored_change", "UNAUTHORIZED_EVENT_CHANGE"),
])
def test_handoff_dependency_grant_is_limited(mutation, code):
    ir, plan, reply, _ = _staging_trial()
    stage, restore = reply["operations"][-2:]
    if mutation == "add_unrelated":
        stage["value"]["events"][0]["prop_id"] = "unrelated"
    elif mutation == "wrong_place":
        stage["value"]["events"][0]["to"]["location"] = {"space_id": "hall", "region_id": "bench"}
    elif mutation == "wrong_holder":
        restore["value"]["events"][0]["to"] = {"state": "held", "actor_id": "guest"}
    elif mutation == "unreachable_pickup":
        restore["value"]["events"].append({"op": "move", "actor_id": "staff", "basis": "移动到另一处",
                                           "to": {"space_id": "hall", "region_id": "bench"}})
    elif mutation == "restore_at_release":
        op = next(row for row in reply["operations"] if row["path"].endswith("samples[1].events"))
        op["value"].extend(restore["value"]["events"])
        reply["operations"].pop()
    elif mutation == "no_restore":
        reply["operations"].pop()
    else:
        ir["shots"][0]["frames"]["samples"][0]["events"].append({
            "op": "set_prop", "prop_id": "tray", "basis": "原稿保留的拿取动作",
            "to": {"state": "held", "actor_id": "staff"},
        })
    recorded = []
    session = DirectorRepair(ir, plan, request_compile_patch=pytest.fail,
                             request_audit_patch=lambda _: reply, record=lambda *x: recorded.append(x))
    candidate = session.compile_initial()
    repaired = session.repair_audit_candidate(candidate, list(required_handoff_findings(candidate)), round_no=1)
    assert repaired is None
    assert recorded[-1][1]["diagnostic"]["code"] == code
    assert session.source_for(candidate) == ir


def _followup_event(to):
    return {"op": "set_prop", "prop_id": "folder", "basis": "后续动作证据", "to": to}


def _relay_trial(*, bound=True):
    ir, plan, reply, valid = _staging_trial()
    goal, = plan["required_handoffs"]
    relay = {**goal, "id": "independent_relay", "giver_id": goal["receiver_id"],
             "receiver_id": goal["giver_id"],
             "reach": {"giver": goal["reach"]["receiver"], "receiver": goal["reach"]["giver"]}}
    relay.pop("receiver_both_hands")
    if bound:
        plan["required_handoffs"].append(relay)
        ir["plan_sha256"] = valid["plan_sha256"] = plan_digest(plan)
    else:
        valid["shots"][0]["handoffs"] = [{key: val for key, val in relay.items() if key != "beat_ref"}]
    frames = valid["shots"][0]["frames"]

    notes = {"ready": "值班员举起文件袋，访客伸手靠近，还未碰到袋底。",
             "joint": "访客掌心托牢袋底，值班员的指尖仍捏着袋口。",
             "release": "值班员松开指尖收手，访客把文件袋稳稳抱在身前。"}

    def mark(phase):
        return {"id": relay["id"], "phase": phase, "basis": notes[phase]}

    for phase, offset in (("ready", 2450), ("joint", 2675)):
        frame = {"segment_index": 1, "offset_ms": offset, "framing": frames["first"]["framing"],
                 "visual_note": notes[phase], "events": [], "handoff_marks": [mark(phase)]}
        reply["operations"].append({"path": "shots[0].frames.samples", "insert": len(frames["samples"]),
                                    "value": frame})
        frames["samples"].append(frame)
    frames["last"].update(events=[_followup_event({"state": "held", "actor_id": relay["receiver_id"]})],
                          handoff_marks=[mark("release")], visual_note=notes["release"])
    reply["operations"].extend({"path": f"shots[0].frames.last.{leaf}", "value": frames["last"][leaf]}
                               for leaf in ("events", "handoff_marks", "visual_note"))
    return ir, plan, reply, valid


@pytest.mark.parametrize("recipient", ["guest", "tech"])
def test_required_handoff_carries_across_cut(recipient):
    _, plan, _, valid = _staging_trial()
    valid["shots"][1]["frames"]["first"]["events"].append(
        _followup_event({"state": "held", "actor_id": recipient}))
    with pytest.raises(SpatialIrError) as err:
        compile_chapter(valid, plan)
    assert err.value.code == "HANDOFF_POST_RELEASE_CONFLICT"
    assert err.value.path == "shots[1].frames.first"
    assert err.value.evidence["receiver_id"] == "staff"


def test_unfrozen_relay_cannot_unlock_a_frozen_receipt():
    _, plan, _, valid = _relay_trial(bound=False)
    with pytest.raises(SpatialIrError) as err:
        compile_chapter(valid, plan)
    assert err.value.code == "HANDOFF_POST_RELEASE_CONFLICT"


def test_replaying_another_timeline_does_not_erase_post_release_obligation():
    _, plan, _, valid = _staging_trial()
    valid["flashbacks"] = [{"id": "past", "initial": copy.deepcopy(valid["initial"])}]
    valid["shots"][1]["timeline"] = "past"
    past_start = valid["shots"][1]["frames"]["first"]["events"].pop()
    valid["flashbacks"][0]["initial"]["actors"]["staff"] = past_start["to"]
    valid["shots"][2]["frames"]["first"]["events"].clear()
    checked = compile_chapter(valid, plan)
    prop = lambda shot: next(row for row in shot["frame_prop_states"]["lf"] if row["id"] == "folder")
    assert prop(checked["shots"][1])["holder"] == "访客乙"
    assert prop(checked["shots"][2])["holder"] == "值班员甲"
    valid["shots"][2]["frames"]["last"]["events"].append(
        _followup_event({"state": "held", "actor_id": "guest"}))
    with pytest.raises(SpatialIrError) as err:
        compile_chapter(valid, plan)
    assert err.value.code == "HANDOFF_POST_RELEASE_CONFLICT"
    assert err.value.path == "shots[2].frames.last"


@pytest.mark.parametrize("mode", ["no_permission", "wrong_region", "valid", "repair_cannot_remove"])
def test_followup_placement_requires_its_own_frozen_permission(mode):
    ir, plan, reply, valid = _staging_trial()
    goal, = plan["required_handoffs"]
    loc = goal["reach"]["receiver"]
    actual = {"space_id": "hall", "region_id": "bench"} if mode == "wrong_region" else loc
    event = _followup_event({"state": "placed", "location": actual})
    valid["shots"][0]["frames"]["last"]["events"].append(event)
    if mode != "no_permission":
        goal["allow_followup_placement"] = {"beat_ref": goal["beat_ref"], "location": loc}
        ir["plan_sha256"] = valid["plan_sha256"] = plan_digest(plan)
    if mode in {"no_permission", "wrong_region"}:
        with pytest.raises(SpatialIrError) as err:
            compile_chapter(valid, plan)
        assert err.value.code == "HANDOFF_POST_RELEASE_CONFLICT"
    else:
        compiled = compile_chapter(valid, plan)
        prop = next(row for row in compiled["shots"][0]["frame_prop_states"]["lf"] if row["id"] == "folder")
        assert prop["state"] == "placed"
    if mode == "repair_cannot_remove":
        ir["shots"][0]["frames"]["last"]["events"].append(event)
        reply["operations"].append({"path": "shots[0].frames.last.events", "value": []})
        recorded = []
        session = DirectorRepair(ir, plan, request_compile_patch=pytest.fail, request_audit_patch=lambda _: reply,
                                 record=lambda *args: recorded.append(args))
        draft = session.compile_initial()
        assert session.repair_audit_candidate(draft, list(required_handoff_findings(draft)), round_no=1) is None
        assert recorded[-1][1]["diagnostic"]["code"] == "UNAUTHORIZED_HANDOFF_FOLLOWUP_EDIT"
        assert session.source_for(draft) == ir


def test_bound_cross_shot_placement_keeps_the_legitimate_original_path():
    _, plan, _, valid = _staging_trial()
    loc = {"space_id": "station", "region_id": "table"}
    valid["shots"][1]["frames"]["last"]["events"].append(_followup_event({"state": "placed", "location": loc}))
    plan["required_handoffs"][0]["allow_followup_placement"] = {"beat_ref": 2, "location": loc}
    valid["plan_sha256"] = plan_digest(plan)
    checked = compile_chapter(valid, plan)
    prop = next(row for row in checked["shots"][1]["frame_prop_states"]["lf"] if row["id"] == "folder")
    assert prop["state"] == "placed" and prop["space_id"] == "station"


def _retiming_trial(mode):
    _, plan, _, ir = _staging_trial()
    goal, = plan["required_handoffs"]
    loc = goal["reach"]["receiver"]
    goal["allow_followup_placement"] = {"beat_ref": goal["beat_ref"], "location": loc}
    ir["plan_sha256"] = plan_digest(plan)
    ir["initial"]["props"]["tray"] = {"state": "placed", "location": {"space_id": "hall", "region_id": "bench"}}
    frames = ir["shots"][0]["frames"]
    for frame in [frames["first"], *frames["samples"], frames["last"]]:
        frame["events"] = [event for event in frame["events"] if event.get("prop_id") != "tray"]
    frames["last"].update(events=[_followup_event({"state": "placed", "location": loc})],
                          visual_note="值班员将袋平放在柜台，抽开双手。")
    frames["samples"][2]["visual_note"] = "视点对准柜台边缘，交接的双手都在画面内。"
    frames["samples"][3]["visual_note"] = "交接双方的手指分开，镜头跟着袋口逐渐稳定。"
    joint = frames["samples"][1].pop("handoff_marks")
    release = copy.deepcopy(frames["samples"][2]["handoff_marks"])
    transfer = copy.deepcopy(frames["samples"][2]["events"])
    if mode == "overwrite_without_release_mark":
        frames["samples"][2].pop("handoff_marks")
    valid = copy.deepcopy(ir)
    result_frames = valid["shots"][0]["frames"]
    ops = []

    def edit(frame, leaf, value):
        target = result_frames[frame] if isinstance(frame, str) else result_frames["samples"][frame]
        target[leaf] = value
        name = frame if isinstance(frame, str) else f"samples[{frame}]"
        ops.append({"path": f"shots[0].frames.{name}.{leaf}", "value": value})

    edit(1, "handoff_marks", joint)
    if mode != "add_joint_only":
        edit(2, "handoff_marks", [])
        edit(2, "events", [])
        if mode == "earlier_preserve":
            frame = {"segment_index": 1, "offset_ms": 600, "framing": frames["first"]["framing"],
                     "events": transfer, "handoff_marks": release, "visual_note": "访客松指，值班员独自承稳。"}
            result_frames["samples"].insert(2, frame)
            ops.append({"path": "shots[0].frames.samples", "insert": 2, "value": frame})
        else:
            target = "last" if mode in {"overwrite_placement", "overwrite_without_release_mark"} else 3
            edit(target, "events", transfer)
            edit(target, "handoff_marks", release)
    return ir, plan, {"operations": ops}, valid


def test_retiming_cannot_move_release_behind_the_unchanged_followup():
    ir, plan, _, _ = _retiming_trial("add_joint_only")
    frames = ir["shots"][0]["frames"]
    placement = frames["last"]["events"].pop()
    frames["samples"][3]["events"] = [placement]
    release_mark = frames["samples"][2]["handoff_marks"]
    transfer = frames["samples"][2]["events"]
    ready = frames["first"]["handoff_marks"]
    joint = [{"id": "handoff", "phase": "joint", "basis": "双方同托袋底"}]

    def op(token, field, value):
        return {"path": f"shots[0].frames.{token}.{field}", "value": value}

    reply = {"operations": [op("first", "handoff_marks", []),
                            op("samples[2]", "handoff_marks", []), op("samples[2]", "events", []),
                            op("last", "handoff_marks", release_mark), op("last", "events", transfer)]}
    for i, offset, marks, events in (
        (4, 2500, ready, [_followup_event({"state": "held", "actor_id": "guest"})]),
        (5, 2700, joint, []),
    ):
        reply["operations"].append({"path": "shots[0].frames.samples", "insert": i, "value": {
            "segment_index": 1, "offset_ms": offset, "framing": frames["first"]["framing"],
            "events": events, "handoff_marks": marks, "visual_note": "交接参与者在柜台旁就位",
        }})
    recorded = []
    repair = DirectorRepair(ir, plan, request_compile_patch=pytest.fail,
                            request_audit_patch=lambda _: reply, record=lambda *items: recorded.append(items))
    draft = repair.compile_initial()
    assert repair.repair_audit_candidate(draft, list(required_handoff_findings(draft)), round_no=1) is None
    assert recorded[-1][1]["diagnostic"]["code"] == "UNAUTHORIZED_HANDOFF_FOLLOWUP_EDIT"
    assert recorded[-1][1]["diagnostic"]["evidence"]["at_ms"] == 5250


@pytest.mark.parametrize("mode", [
    "abstain", "transfer", "temporary_staging", "return", "third_party", "no_op_write", "frozen_relay",
    "add_joint_only", "overwrite_placement", "overwrite_without_release_mark", "later_preserve", "earlier_preserve",
])
def test_required_goal_through_actual_repair_commit_and_readback(tmp_path, mode):
    if mode == "frozen_relay":
        ir, plan, reply, valid = _relay_trial()
    elif mode in {"abstain", "transfer"}:
        ir, plan, reply, valid = _without_witness("remove_transfer")
    elif mode in {"add_joint_only", "overwrite_placement", "overwrite_without_release_mark",
                  "later_preserve", "earlier_preserve"}:
        ir, plan, reply, valid = _retiming_trial(mode)
    else:
        ir, plan, reply, valid = _staging_trial()
    recipient = {"return": "guest", "third_party": "tech", "no_op_write": "staff"}.get(mode)
    if recipient:
        reply["operations"].append({"path": "shots[0].frames.last.events",
                                    "value": [_followup_event({"state": "held", "actor_id": recipient})]})
    (tmp_path / "trial.json").write_text(json.dumps([ir, plan, reply, valid, mode], ensure_ascii=False),
                                         encoding="utf-8")
    root = Path(__file__).resolve().parents[2]
    env = dict(os.environ, PYTHONPATH=str(root), PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1",
               OUTPUT_BASE=str(tmp_path / "output"), BOOK_NAME=ir["identity"]["book_name"],
               NOVEL_NAME="isolated_required_handoff", BOOK_INDEX="1", NOVEL_CHAPTER="1",
               HOOK_ENABLED="0", STEP01_AUDIT_ONLY="0", EPISODE_SPLIT_ENABLED="0",
               DURATION_MIN_SEC="12", DURATION_TARGET_MIN_SEC="15",
               DURATION_TARGET_MAX_SEC="22", DURATION_MAX_SEC="30",
               STEP01_LOG_PATH=str(tmp_path / "step01.log"), FORCE_REGEN="1")
    proc = subprocess.run([sys.executable, "-B", "-c", _COMMIT_CHILD], cwd=tmp_path,
                          env=env, capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert proc.returncode == 0, proc.stdout[-5500:] + proc.stderr[-4000:]


_COMMIT_CHILD = """
import copy
import json
from pathlib import Path
import socket
from unittest.mock import patch

from shared.quality_gate import compute_script_revision
from step01_script_gen import audit, main
from step01_script_gen.orchestrator import runtime as rt
from step01_v2.chapter import compile_chapter
from step01_v2.handoff import build_bound_handoff
from step01_v2.handoff_evidence import required_handoff_findings
from step01_v2.repair import DirectorRepair

source, plan, reply, expected, mode = json.loads(Path("trial.json").read_text(encoding="utf-8"))
reject = {"return": "HANDOFF_POST_RELEASE_CONFLICT", "third_party": "HANDOFF_POST_RELEASE_CONFLICT",
          "no_op_write": "UNAUTHORIZED_HANDOFF_FOLLOWUP_EDIT",
          "overwrite_placement": "UNAUTHORIZED_HANDOFF_FOLLOWUP_EDIT",
          "overwrite_without_release_mark": "UNAUTHORIZED_HANDOFF_FOLLOWUP_EDIT"}.get(mode)
adopt = mode != "abstain" and reject is None
recorded = []
directory = Path(rt.CHAPTER_DIR).resolve()
assert directory.is_relative_to((Path.cwd() / "output").resolve())
directory.mkdir(parents=True, exist_ok=True)
calls = []
def offline(*args, **kwargs):
    raise AssertionError("real network request")
def audit_stub(novel, plan, script, **kw):
    return audit.AuditResult("ok", [], "")
def respond(packet):
    calls.append(copy.deepcopy(packet))
    assert packet["blocking"][0]["entity_id"] == "handoff"
    if mode != "abstain":
        assert all(op["path"] in packet["allow_samples_insert" if "insert" in op else "allowed_updates"]
                   for op in reply["operations"]), packet
    if "allow_followup_placement" in plan["required_handoffs"][0]:
        lock, = packet["protected_handoff_events"]
        assert lock["path"] == "shots[0].frames.last" and lock["at_ms"] == 6000
        assert lock["event"] == source["shots"][0]["frames"]["last"]["events"][0]
        lock["event"]["to"] = {}  # Mutating the request copy must not affect the actual authority.
    if source["initial"]["props"]["tray"].get("actor_id") == "staff":
        conflict, = packet["handoff_staging_conflicts"]["shots[0]"]
        assert (conflict["goal_id"], conflict["prop_id"], conflict["receiver_id"]) == ("handoff", "tray", "staff")
        for scope in packet["event_scopes"]:
            assert scope["entity_id"] != "unrelated"
            if scope["entity_id"] == "tray":
                assert scope["path"] != "shots[0].frames.first.events"
                assert scope["allowed_ops"] == ["set_prop"]
    return {"abstain": True} if mode == "abstain" else reply

source_before = copy.deepcopy(source)
session = DirectorRepair(source, plan, request_compile_patch=offline, request_audit_patch=respond,
                         audit_limit=1, record=lambda *record: recorded.append(record))
candidate = session.compile_initial()
assert list(required_handoff_findings(candidate))
with (patch.object(socket.socket, "connect", offline), patch.object(socket.socket, "connect_ex", offline),
      patch.object(audit, "run_same_model_audit_with_status", audit_stub)):
    saved, result = main._commit_step01_outputs(candidate,
        '值班员甲问：“封条还在吗？”技术员丙答：“在。”',
        plan=plan, bind_identity=True, prior_handoff_revision="", director_repair=session)
assert source == source_before
assert (session.audit_calls + session.pre_audit_calls) == 1 and len(calls) == 1, (session.last_rejection, result)
if not adopt:
    assert result["status"] == "BLOCK" and not rt.OUTPUT_FILE.is_file(), result
    assert any(i["code"] == "DIRECTOR_REQUIRED_HANDOFF_UNPROVEN" for i in result["blocking"]), result
    if reject:
        failed, = [payload for key, payload in recorded if key == "rejected_patch"]
        assert failed["diagnostic"]["code"] == reject, failed
else:
    assert result["status"] == "COMMITTED", (session.last_rejection, result)
    assert session.source_for(saved) == expected
    assert not list(required_handoff_findings(saved))
    on_disk = json.loads(rt.OUTPUT_FILE.read_text(encoding="utf-8-sig"))
    receipt = build_bound_handoff(expected, plan, directory)
    assert receipt["source_binding"]["script_revision"] == result["revision"]
    assert on_disk["shots"][0]["director_handoffs"] == compile_chapter(expected, plan)["shots"][0]["director_handoffs"]
    if mode == "frozen_relay":
        assert [p["id"] for p in on_disk["shots"][0]["director_handoffs"]] == ["handoff", "independent_relay"]
        assert receipt["props"]["folder"]["actor_id"] == "guest"
    if mode == "temporary_staging":
        assert receipt["props"]["folder"]["actor_id"] == "staff"
    if mode in {"add_joint_only", "later_preserve", "earlier_preserve"}:
        assert receipt["props"]["folder"]["state"] == "placed"
        assert receipt["props"]["folder"]["location"] == {"space_id": "hall", "region_id": "counter"}
        assert session.source_for(saved)["shots"][0]["frames"]["last"]["events"] == source["shots"][0]["frames"]["last"]["events"]
    # Same baseline, frozen authorization and payload must yield the same result twice.
    again = DirectorRepair(source, plan, request_compile_patch=offline, request_audit_patch=respond, audit_limit=1)
    before = again.compile_initial()
    repeated = again.repair_audit_candidate(before, list(required_handoff_findings(before)), round_no=1)
    assert repeated == compile_chapter(expected, plan) == compile_chapter(expected, plan)
    assert compute_script_revision(on_disk) == result["revision"]
"""
