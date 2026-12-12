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


@pytest.mark.parametrize("mode", ["abstain", "transfer", "temporary_staging"])
def test_required_goal_through_actual_repair_commit_and_readback(tmp_path, mode):
    adopt = mode != "abstain"
    ir, plan, reply, valid = _staging_trial() if mode == "temporary_staging" else _without_witness("remove_transfer")
    (tmp_path / "trial.json").write_text(json.dumps([ir, plan, reply, valid, adopt], ensure_ascii=False),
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

source, plan, reply, expected, adopt = json.loads(Path("trial.json").read_text(encoding="utf-8"))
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
    if adopt:
        assert all(op["path"] in packet["allow_samples_insert" if "insert" in op else "allowed_updates"]
                   for op in reply["operations"]), packet
    if source["initial"]["props"]["tray"].get("actor_id") == "staff":
        conflict, = packet["handoff_staging_conflicts"]["shots[0]"]
        assert (conflict["goal_id"], conflict["prop_id"], conflict["receiver_id"]) == ("handoff", "tray", "staff")
        for scope in packet["event_scopes"]:
            assert scope["entity_id"] != "unrelated"
            if scope["entity_id"] == "tray":
                assert scope["path"] != "shots[0].frames.first.events"
                assert scope["allowed_ops"] == ["set_prop"]
    return reply if adopt else {"abstain": True}

source_before = copy.deepcopy(source)
session = DirectorRepair(source, plan, request_compile_patch=offline, request_audit_patch=respond, audit_limit=1)
candidate = session.compile_initial()
assert list(required_handoff_findings(candidate))
with (patch.object(socket.socket, "connect", offline), patch.object(socket.socket, "connect_ex", offline),
      patch.object(audit, "run_same_model_audit_with_status", audit_stub)):
    saved, result = main._commit_step01_outputs(candidate,
        '值班员甲问：“封条还在吗？”技术员丙答：“在。”',
        plan=plan, bind_identity=True, prior_handoff_revision="", director_repair=session)
assert source == source_before
assert session.audit_calls == 1 and len(calls) == 1, (session.last_rejection, result)
if not adopt:
    assert result["status"] == "BLOCK" and not rt.OUTPUT_FILE.is_file(), result
    assert any(i["code"] == "DIRECTOR_REQUIRED_HANDOFF_UNPROVEN" for i in result["blocking"]), result
else:
    assert result["status"] == "COMMITTED", (session.last_rejection, result)
    assert session.source_for(saved) == expected
    assert not list(required_handoff_findings(saved))
    on_disk = json.loads(rt.OUTPUT_FILE.read_text(encoding="utf-8-sig"))
    receipt = build_bound_handoff(expected, plan, directory)
    assert receipt["source_binding"]["script_revision"] == result["revision"]
    assert on_disk["shots"][0]["director_handoffs"] == compile_chapter(expected, plan)["shots"][0]["director_handoffs"]
    # Same baseline, frozen authorization and payload must yield the same result twice.
    again = DirectorRepair(source, plan, request_compile_patch=offline, request_audit_patch=respond, audit_limit=1)
    before = again.compile_initial()
    repeated = again.repair_audit_candidate(before, list(required_handoff_findings(before)), round_no=1)
    assert repeated == compile_chapter(expected, plan) == compile_chapter(expected, plan)
    assert compute_script_revision(on_disk) == result["revision"]
"""
