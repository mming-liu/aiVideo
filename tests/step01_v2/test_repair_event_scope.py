"""An exact frame target is not permission to rewrite its event array."""
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest
from test_chapter import _director2

from step01_v2.compiler import SpatialIrError
from step01_v2.repair import DirectorRepair
from step01_v2.repair_event_scope import EventScopes, target_entity


def _departure_with_handoff():
    source, plan = _director2()
    frames = source["shots"][0]["frames"]
    for frame in (frames["first"], *frames["samples"], frames["last"]):
        frame["framing"] = {"space_id": "hall", "coverage": "full"}
    source["props"].append({"id": "receipt", "label": "签字回执"})
    source["initial"]["props"]["receipt"] = {"state": "held", "actor_id": "guest"}
    frames["last"]["visual_note"] = "访客把签字回执递给值班员。"
    frames["last"]["events"] = [{
        "op": "set_prop", "prop_id": "receipt", "to": {"state": "held", "actor_id": "staff"},
        "basis": "访客交给值班员",
    }]
    return source, plan


@pytest.mark.parametrize("drop", [True, False])
def test_exit_patch_rejects_unrelated_receipt_removal_at_real_commit(tmp_path, drop):
    source, plan = _departure_with_handoff()
    (tmp_path / "trial.json").write_text(json.dumps([source, plan], ensure_ascii=False), encoding="utf-8")
    root = Path(__file__).resolve().parents[2]
    env = dict(os.environ, PYTHONPATH=str(root), PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1",
               OUTPUT_BASE=str(tmp_path / "output"), BOOK_NAME=source["identity"]["book_name"],
               NOVEL_NAME="isolated_director_events", BOOK_INDEX="1", NOVEL_CHAPTER="1",
               HOOK_ENABLED="0", STEP01_AUDIT_ONLY="0", EPISODE_SPLIT_ENABLED="0",
               DURATION_MIN_SEC="12", DURATION_TARGET_MIN_SEC="15",
               DURATION_TARGET_MAX_SEC="22", DURATION_MAX_SEC="30",
               STEP01_LOG_PATH=str(tmp_path / "step01.log"), FORCE_REGEN="1")
    result = subprocess.run([sys.executable, "-B", "-c", _STAGED, str(drop)], cwd=tmp_path,
                            env=env, capture_output=True, text=True, encoding="utf-8", timeout=90)
    assert result.returncode == 0, result.stdout[-9000:] + result.stderr[-5500:]


_STAGED = """
import json
from pathlib import Path
import socket
import sys
from unittest.mock import patch

from shared.publish_txn import PublishTransaction
from step01_script_gen import audit, main
from step01_script_gen.orchestrator import runtime as rt
from step01_v2.repair import DirectorRepair

drop = sys.argv[-1] == 'True'
source, plan = json.loads(Path("trial.json").read_text(encoding="utf-8"))
directory = Path(rt.CHAPTER_DIR).resolve()
assert directory.is_relative_to((Path.cwd() / "output").resolve())
directory.mkdir(parents=True, exist_ok=True)
audit_calls = []
recorded = []
issue = rt.Issue(
    code="model_audit_FACT_MISSING", severity="visual_risk",
    message="缺少访客离场", shot_id="1", frame_id="lf",
    entity_id="访客乙", field_path="frame_layouts.lf[0].on_screen",
    repair_targets=[{"shot_id":"1","field_path":p}
                    for p in ("frame_layouts.lf[0].on_screen", "lf_desc", "motion_desc")],
    repairable=True, closure_condition="actor_exit",
)

def offline(*args, **kwargs):
    raise AssertionError("Network forbidden")

def audit_stub(novel, plan, script, **kwargs):
    audit_calls.append(bool(kwargs.get("verify_only")))
    return audit.AuditResult("ok", [] if kwargs.get("verify_only") else [issue], "")

def patch_reply(packet):
    path = "shots[0].frames.last.events"
    assert [row["entity_id"] for row in packet["event_scopes"] if row["path"] == path] == ["guest"]
    old = source["shots"][0]["frames"]["last"]["events"]
    exit_event = {"op":"exit","actor_id":"guest","basis":"访客走出门口，离开前厅。"}
    return {"operations":[
        {"path":path,"value":([] if drop else old) + [exit_event]},
        {"path":"shots[0].frames.last.visual_note","value":"值班员接到回执；访客走出门口，离开前厅。"},
        {"path":"shots[0].segments[1].motion","value":"值班员转头发问，访客乙交出回执后起身走出门口并离场。"},
    ]}

class ReachedPublish(BaseException):
    pass

def stop_at_publish(*args, **kwargs):
    raise ReachedPublish

repair = DirectorRepair(source, plan, request_compile_patch=offline,
                        request_audit_patch=patch_reply, audit_limit=1,
                        record=lambda event, payload: recorded.append((event, payload)))
candidate = repair.compile_initial()
assert candidate["shots"][0]["frame_layouts"]["lf"][0]["name"] == issue.entity_id
with (patch.object(socket.socket, "connect", offline),
      patch.object(audit, "run_same_model_audit_with_status", audit_stub),
      patch.object(PublishTransaction, "begin", stop_at_publish)):
    try:
        saved, result = main._commit_step01_outputs(
            candidate, '值班员甲问：“封条还在吗？”技术员丙答：“在。”访客交出回执后离开。',
            plan=plan, bind_identity=True, prior_handoff_revision="", director_repair=repair)
    except ReachedPublish:
        assert not drop, "Rejected compound patch must not reach publishing"
        saved = json.loads((directory / "_staged" / rt.OUTPUT_FILE.name).read_text(encoding="utf-8"))
        assert saved["shots"][0]["frame_layouts"]["lf"][0]["presence"] == "absent"
    else:
        assert drop and result["status"] == "BLOCK", result
        assert recorded[-1][1]["diagnostic"]["code"] == "UNAUTHORIZED_EVENT_CHANGE", recorded
        assert saved["shots"][0]["frame_layouts"]["lf"][0]["presence"] == "present"
        assert repair.source_for(saved) == source
assert audit_calls == ([False] if drop else [False, True]), audit_calls
receipt = next(row for row in saved["shots"][0]["frame_prop_states"]["lf"] if row["id"] == "receipt")
assert receipt["holder"] == "值班员甲", receipt
assert not rt.OUTPUT_FILE.exists()
"""


def test_protected_event_order_and_typed_ops_fail_closed():
    event_list = ("shots", 0, "frames", "last", "events")
    receipt = {"op":"set_prop", "prop_id":"receipt", "to":{"state":"held", "actor_id":"staff"}}
    move = {"op":"move", "actor_id":"guest", "to":{"space_id":"hall", "region_id":"counter"}}
    other = {"op":"move", "actor_id":"tech", "to":{"space_id":"station", "region_id":"door"}}
    exit_guest = {"op":"exit", "actor_id":"guest"}
    scopes = EventScopes()
    scopes.grant(event_list, ("actor", "guest"), ops={"move"})
    scopes.verify(event_list, [receipt, other], [receipt, move, other], "events")
    for changed in ([other, receipt, move], [receipt, move], [receipt, exit_guest, other]):
        with pytest.raises(SpatialIrError) as exc:
            scopes.verify(event_list, [receipt, other], changed, "events")
        assert exc.value.code == "UNAUTHORIZED_EVENT_CHANGE"


def test_inserted_sample_cannot_smuggle_event_for_another_entity():
    source, plan = _departure_with_handoff()
    sample = {"segment_index": 1, "position": "late", "visual_note": "访客走到门口",
              "framing":{"space_id":"hall", "coverage":"full"}, "events":[{
                  "op":"set_prop", "prop_id":"receipt", "to":{"state":"held", "actor_id":"tech"},
                  "basis":"未经授权的道具交接",
              }]}
    packet_seen = []
    recorded = []

    def propose(packet):
        packet_seen.append(deepcopy(packet))
        return {"operations":[{"path":"shots[0].frames.samples", "insert":2, "value":sample}]}
    session = DirectorRepair(source, plan, request_compile_patch=None, request_audit_patch=propose,
                             record=lambda event, payload: recorded.append((event, payload)))
    initial = session.compile_initial()
    issue = {"code":"FACT_MISSING", "repair_targets":[{"shot_id":"1", "field_path":"motion_desc"}],
             "entity_id":"guest"}
    assert session.repair_audit_candidate(initial, [issue], round_no=1) is None
    assert packet_seen[0]["allow_samples_insert"] == ["shots[0].frames.samples"]
    assert recorded[-1][1]["diagnostic"]["code"] == "UNAUTHORIZED_EVENT_CHANGE"
    assert session.source_for(initial) == source


def test_stale_index_cannot_reassign_explicit_entity_target():
    source, _ = _departure_with_handoff()
    projected = {"frame_layouts":{"lf":[{"name":"值班员甲"},{"name":"访客乙"}]}}
    key = ("frame_layouts","lf",0,"on_screen")
    assert target_entity(source, projected, key, "guest") is None
    assert target_entity(source, projected, key, "staff") == ("actor", "staff")


def test_adjacent_enter_transfer():
    from step01_v2 import repair as m

    source, plan = _director2()
    shots = source["shots"]
    old = {"op": "enter", "actor_id": "guest", "basis": "访客到达",
           "to": {"space_id": "station", "region_id": "door"}}
    shots[0]["frames"]["last"]["events"].append({"op": "exit", "actor_id": "guest", "basis": "离开"})
    shots[2]["frames"]["first"]["events"].append(old)
    before = deepcopy(source)
    path = "shots[1].frames.first.events"
    first = shots[1]["frames"]["first"]["events"]
    ops = [{"path": path, "value": first + [dict(old, basis="访客提前到达")]}]
    packets = []
    dr = DirectorRepair(source, plan, request_compile_patch=None,
                        request_audit_patch=lambda p: packets.append(p) or {"operations": ops})
    base = dr.compile_initial()
    issue = {"code": "model_audit_SUBJECT_MISSING_FROM_LAYOUT", "entity_id": "guest",
             "repair_targets": [{"shot_id": "2", "field_path": "frame_layouts.ff[0].presence"}]}
    out = dr.repair_audit_candidate(base, [issue], round_no=1)
    assert out, dr.last_rejection
    expected = deepcopy(before)
    expected["shots"][1]["frames"]["first"]["events"] = ops[0]["value"]
    expected["shots"][2]["frames"]["first"]["events"].pop()
    assert dr.source_for(out) == expected
    assert source == before == dr.source_for(base)
    assert dr.salvage_excluding_shots(base, {3}) is None
    assert packets[0]["atomic_enter_transfers"][0]["event"] == old
    assert "shots[2].frames.first.events" not in packets[0]["allowed_updates"]

    pair = packets[0]["atomic_enter_transfers"][0]
    for change in ("location", "actor", "exit", "move"):
        trial = deepcopy(before)
        frames = trial["shots"][1]["frames"]
        new = deepcopy(ops[0]["value"][-1])
        frames["first"]["events"].append(new)
        if change == "location":
            new["to"]["region_id"] = "table"
        elif change == "actor":
            new["actor_id"] = "staff"
        else:
            event = {"op": change, "actor_id": "guest", "basis": "访客离开门口"}
            if change == "move":
                event["to"] = {"space_id": "station", "region_id": "table"}
            frames["samples"][0]["events"].append(event)
        m._transfer_enter(before, trial, pair)
        assert trial["shots"][2] == before["shots"][2]
