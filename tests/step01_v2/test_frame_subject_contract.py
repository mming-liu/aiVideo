"""Exact archived independent audit fixtures, no real model calls."""
from copy import deepcopy
import hashlib
import json

import pytest

from shared.plan_cache import plan_digest
from shared.quality_gate import compute_script_revision
from step01_v2.compiler import SpatialIrError
from step01_v2.frame_subject_contract import bind_frame_subject, frame_subject_issues
from step01_v2.visual_actor_obligations import visual_actor_presence_issues


def case(tmp_path):
    novel = "人群站在门前，接过通知。"
    evidence = [{"fact_id": "f01", "lock_fact_id": "F1", "beat_ref": 1,
                 "start": 0, "end": len(novel), "excerpt": novel}]
    voice = {"lock": {"source_revision": hashlib.sha256(novel.encode()).hexdigest(),
                      "facts": [{"uid": "F1", "sources": [{"start": 0, "end": len(novel)}]}]}}
    plan = {"voice_contract": voice, "lightweight_plan": {"route": "two_stage_v2",
             "voice_lock_sha256": plan_digest(voice)}, "fact_locks": {"f01": {"evidence_spans": [novel]}},
             "shot_beats": ["节拍：接通知｜原文依据：" + novel + "｜载体：画面"]}
    source = {"plan_sha256": plan_digest(plan), "actors": [{"id": "group", "name": "人群"}],
              "shots": [{"beat_refs": [1], "frames": {"last": {"visual_note": novel}}}]}
    row = {"name": "人群", "presence": "present", "support": {"id": "area", "region_id": "door"},
           "on_screen": False, "visibility_reason": "outside_frame"}
    script = {"step01_v2_source_sha256": plan_digest(source), "chapter_outline": plan,
              "shots": [{"index": 1, "lf_desc": novel, "plan_refs": {"beats": [1]},
                         "frame_layouts": {"lf": [row]}}]}
    target = {"shot_id": "1", "field_path": "frame_layouts.lf[0].on_screen"}
    issue = {"code": "model_audit_SUBJECT_MISSING_FROM_LAYOUT", "severity": "advisory",
             "shot_id": "1", "frame_id": "lf", "entity_id": "人群", "field_path": "lf_desc",
             "evidence": novel, "message": "应有入画人群；建议：让人群真实入画。",
             "repair_targets": [target]}
    audit = {"input_revision": compute_script_revision(script), "status": "ok",
             "audit_scope": "final_after_deterministic_fixes", "issues": [issue], "run_id": "fixture",
             "created_at": "2027-01-01T00:00:00", "usage": {"input_tokens": 42, "output_tokens": 12}}
    raw_issue = {**issue, "code": "SUBJECT_MISSING_FROM_LAYOUT", "severity": "warning",
                 "impact": "应有入画人群", "minimal_fix": "让人群真实入画。"}
    raw_issue.pop("message")
    directory = tmp_path / "step01_call_bodies"
    directory.mkdir()
    body, prompt = directory / "fixture123.txt", directory / "fixture123.prompt.txt"
    data = json.dumps({"issues": [raw_issue]}, ensure_ascii=False).encode("utf8")
    sent = b"synthetic unit test"
    body.write_bytes(data)
    prompt.write_bytes(sent)
    record = {"run_id": audit["run_id"], "ts": audit["created_at"], "phase": "final_audit",
              "schema": "script_audit", "call_id": "fixture123", "ok": True, "archived": True,
              "truncated": False, "finish_reason": "stop", "input_tokens": 42, "output_tokens": 12,
              "response_path": str(body), "prompt_path": str(prompt),
              "response_bytes": len(data), "response_sha1": hashlib.sha1(data).hexdigest(),
              "prompt_bytes": len(sent), "prompt_sha256": hashlib.sha256(sent).hexdigest()}
    ledger = tmp_path / "step01_calls.jsonl"
    ledger.write_text(json.dumps(record) + "\n", encoding="utf8")
    return source, plan, novel, script, audit, issue, ledger, evidence


def test_exact_subject_binding_and_candidate_gate(tmp_path):
    source, plan, novel, script, audit, issue, ledger, evidence = case(tmp_path)
    ob = bind_frame_subject(source, plan, novel, script, audit, issue, ledger=ledger,
                            actor_id="group", evidence=evidence)
    assert ob["audit"]["call_id"] == "fixture123"
    assert frame_subject_issues(script, source, ob)
    after, changed = deepcopy(script), deepcopy(source)
    after["shots"][0]["frame_layouts"]["lf"][0]["on_screen"] = True
    assert frame_subject_issues(after, changed, ob)  # merely flipping projected row is not enough
    changed["shots"][0]["frames"]["last"]["intent"] = {"visible_actors": ["group"]}
    after["step01_v2_source_sha256"] = plan_digest(changed)
    assert not frame_subject_issues(after, changed, ob)
    assert not visual_actor_presence_issues(after, [ob], source=changed)
    other = deepcopy(after)
    other["shots"][0]["frame_layouts"]["lf"][0]["on_screen"] = False
    other["shots"].append(deepcopy(after["shots"][0]))
    assert visual_actor_presence_issues(other, [ob], source=changed)
    with pytest.raises(SpatialIrError):
        frame_subject_issues(after, changed, {**ob, "actor_id": "fake"})


@pytest.mark.parametrize("damage", ["foreign_source", "wrong_actor", "wrong_target", "not_present",
                                    "nonexact_evidence", "wrong_beat", "archive_tamper", "unrelated_warning"])
def test_no_blanket_escalation_of_advisories(tmp_path, damage):
    source, plan, novel, script, audit, issue, ledger, evidence = case(tmp_path)
    actor = "group"
    if damage == "foreign_source":
        novel += " extra"
    elif damage == "wrong_actor":
        actor = "fake"
    elif damage == "wrong_target":
        issue["repair_targets"][0]["field_path"] = "frame_layouts.ff[0].on_screen"
    elif damage == "not_present":
        script["shots"][0]["frame_layouts"]["lf"][0]["presence"] = "absent"
        audit["input_revision"] = compute_script_revision(script)
    elif damage == "nonexact_evidence":
        evidence[0]["excerpt"] += " extra"
    elif damage == "wrong_beat":
        evidence[0]["beat_ref"] = 2
    elif damage == "archive_tamper":
        (tmp_path / "step01_call_bodies" / "fixture123.txt").write_text("{}", encoding="utf8")
    elif damage == "unrelated_warning":
        issue["code"] = "model_audit_FF_RESULT_LEAK"
    with pytest.raises(SpatialIrError):
        bind_frame_subject(source, plan, novel, script, audit, issue, ledger=ledger,
                           actor_id=actor, evidence=evidence)
