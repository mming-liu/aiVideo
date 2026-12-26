
"""Director opt-in, real commit gates; no providers and only temporary output."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest
from test_chapter import _director2


@pytest.mark.parametrize("case", ["text", "crop", "crop_text", "move", "exit", "exit_untyped"])
def test_director_g1_through_staged_commit(tmp_path, case):
    ir, plan = _director2()
    frames = ir["shots"][0]["frames"]
    for frame in (frames["first"], *frames["samples"], frames["last"]):
        frame["framing"] = {"space_id": "hall", "coverage": "full"}
    frames["last"]["visual_note"] = "值班员甲留在柜台，访客乙空手站在长凳旁。"
    (tmp_path / "trial.json").write_text(json.dumps([ir, plan], ensure_ascii=False), encoding="utf-8")
    root = Path(__file__).resolve().parents[2]
    env = dict(os.environ, PYTHONPATH=str(root), PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1",
               OUTPUT_BASE=str(tmp_path / "output"), BOOK_NAME=ir["identity"]["book_name"],
               NOVEL_NAME="isolated_g1_director", BOOK_INDEX="1", NOVEL_CHAPTER="1",
               HOOK_ENABLED="0", STEP01_AUDIT_ONLY="0", EPISODE_SPLIT_ENABLED="0",
               DURATION_MIN_SEC="12", DURATION_TARGET_MIN_SEC="15",
               DURATION_TARGET_MAX_SEC="22", DURATION_MAX_SEC="30",
               STEP01_LOG_PATH=str(tmp_path / "step01.log"), FORCE_REGEN="1")
    proc = subprocess.run([sys.executable, "-B", "-c", _CHILD, case], cwd=tmp_path,
                          env=env, capture_output=True, text=True, encoding="utf-8", timeout=90)
    assert proc.returncode == 0, proc.stdout[-9000:] + proc.stderr[-5500:]


_CHILD = """
import json
import socket
import sys
from pathlib import Path
from unittest.mock import patch

from shared.publish_txn import PublishTransaction
from step01_script_gen import audit, main
from step01_script_gen.orchestrator import runtime as rt
from step01_v2.repair import DirectorRepair

case = sys.argv[-1]
ir, plan = json.loads(Path("trial.json").read_text(encoding="utf-8"))
directory = Path(rt.CHAPTER_DIR).resolve()
assert directory.is_relative_to((Path.cwd() / "output").resolve())
directory.mkdir(parents=True, exist_ok=True)
audit_calls = []
repair_calls = []
stage_accepted = []
path = "frame_layouts.lf[0].on_screen"
typed = case != "exit_untyped"
issue = rt.Issue(
    code="model_audit_FACT_MISSING", severity="visual_risk",
    message="缺少访客离场的事实。", shot_id="1", frame_id="lf",
    entity_id="访客乙", field_path="lf_desc", evidence="访客乙空手",
    repair_targets=[{"shot_id":"1","field_path":p} for p in (path, "lf_desc", "motion_desc")],
    repairable=True, closure_condition="actor_exit" if typed else "",
)

def offline(*args, **kwargs):
    raise AssertionError("Network forbidden")

def audit_stub(novel, plan, script, **kwargs):
    audit_calls.append(bool(kwargs.get("verify_only")))
    return audit.AuditResult("ok", [] if kwargs.get("verify_only") else [issue], "")

def response(packet):
    repair_calls.append(packet)
    framing = {"space_id":"hall","coverage":"partial","included_regions":["counter"],"regions_complete":True}
    base = "shots[0].frames.last."
    hide = {"path":base+"framing","value":framing}
    text = {"path":base+"visual_note","value":"值班员甲留在柜台，桌上光影渐暗。"}
    if len(repair_calls) == 2:
        carried = next(item for item in packet["blocking"] if item.get("original_code") == issue.code)
        assert carried["source_revision"] and carried["field_path"] == issue.field_path, carried
        assert {"shot_id":"1","field_path":path} in carried["repair_targets"], carried
        assert base+"events" in packet["allowed_updates"], packet
        return {"operations":[text]}
    if case in ("crop", "crop_text"):
        return {"operations":[hide]}
    if case == "text":
        return {"operations":[text]}
    if case == "move":
        event = {"op":"move","actor_id":"guest","to":{"space_id":"hall","region_id":"counter"},"basis":"访客走到柜台边。"}
        return {"operations":[{"path":base+"events","value":[event]}]}
    event = {"op":"exit","actor_id":"guest","basis":"访客越过门槛，离开前厅。"}
    return {"operations":[
        {"path":base+"events","value":[event]}, text,
        {"path":"shots[0].segments[1].motion","value":"值班员转头发问，访客乙起身走出门口并离场。"},
    ]}

class ReachedPublish(BaseException):
    pass

def stop_at_publish(*args, **kwargs):
    stage_accepted.append(True)
    raise ReachedPublish

repair = DirectorRepair(ir, plan, request_compile_patch=offline,
                        request_audit_patch=response, audit_limit=2 if case=="crop_text" else 1)
candidate = repair.compile_initial()
assert candidate["shots"][0]["frame_layouts"]["lf"][0]["name"] == issue.entity_id
with (patch.object(socket.socket, "connect", offline),
      patch.object(audit, "run_same_model_audit_with_status", audit_stub),
      patch.object(PublishTransaction, "begin", stop_at_publish)):
    try:
        saved, result = main._commit_step01_outputs(
            candidate, '值班员甲问：“封条还在吗？”技术员丙答：“在。”访客乙随后离开前厅。',
            plan=plan, bind_identity=True, prior_handoff_revision="", director_repair=repair)
    except ReachedPublish:
        # R10.10-P / R10.10-S2: three-proof closure legitimately closes untyped visual FACT_MISSING
        # when the director repair emits a verified exit event + visual/motion updates and audit clears.
        assert case in ("exit", "exit_untyped")
        staged = json.loads((directory / "_staged" / rt.OUTPUT_FILE.name).read_text(encoding="utf-8"))
        actor = staged["shots"][0]["frame_layouts"]["lf"][0]
        assert actor["presence"] == "absent" and actor["on_screen"] is False
    else:
        assert case not in ("exit", "exit_untyped") and result["status"] == "BLOCK", result
        assert not stage_accepted and not rt.OUTPUT_FILE.exists()
        if case in ("crop", "crop_text"):
            # R9.1-WP6: cropping an actor off-screen while leaving visual_note referencing
            # them introduces new deterministic blocking issues; commit rejects the
            # regression before spending a verify_only audit round and keeps baseline.
            assert result["repair_outcome"] == "regression", result
            assert result["repair_candidate_status"] == "det_regressed", result
            actor = saved["shots"][0]["frame_layouts"]["lf"][0]
            assert actor["presence"] == "present" and actor["on_screen"] is True
        else:
            assert any(row["code"]=="blocking_unclosed_without_evidence" for row in result["blocking"]), result
            actor = saved["shots"][0]["frame_layouts"]["lf"][0]
            assert actor["presence"] == ("absent" if case == "exit_untyped" else "present")
            assert actor["on_screen"] == (case in ("text", "move"))
if case in ("crop", "crop_text"):
    assert audit_calls == [False], audit_calls
else:
    assert audit_calls == [False] + [True], audit_calls
"""


def test_director_g1_rejects_stale_reused_index_and_other_entity():
    from step01_script_gen.orchestrator import repair_accept as g1
    from step01_script_gen.quality_issues import Issue

    def row(name):
        return {"name": name, "presence": "present", "on_screen": True}

    def script(rows):
        return {"shots": [{"index": 1, "frame_layouts": {"lf": rows}}]}

    target = {"shot_id": "1", "field_path": "frame_layouts.lf[0].on_screen"}
    wrong = {"shot_id": "1", "field_path": "frame_layouts.lf[1].on_screen"}
    issue = Issue("model_audit_FACT_MISSING", "visual_risk", "Expected leave", "1", "lf", "X",
                  repair_targets=[target, wrong], closure_condition="actor_exit")
    before = script([row("X"), row("Y")])
    assert g1._director_g1_repair_targets(before, before, issue) == [target]
    assert g1._director_g1_repair_targets(before, script([row("Y"), row("X")]), issue) == []
    assert g1._director_g1_repair_targets(before, script([]), issue) == []
