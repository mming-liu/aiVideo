"""Offline regression tests for R9.6 (R9.6-1 reasoning/accounting, R9.6-2 flashback check, R9.6-3 identity)."""
from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

from step01_v2 import compiler as compiler_mod
from step01_v2 import production as prod_mod
from step01_v2.repair import DirectorRepair, _projection_revision
from tests.step01_v2._factories import fresh_director2


# ---------------------------------------------------------------------------
# R9.6-1: Audit repair reasoning_effort="low" & noop No IR changes accounting
# ---------------------------------------------------------------------------

def test_r9_6_1_audit_repair_sends_reasoning_effort_low(monkeypatch):
    captured_reqs: list = []

    class _FakeService:
        def generate(self, req):
            captured_reqs.append(req)
            return SimpleNamespace(success=True, text='{"abstain": true}')

    backend = prod_mod.OpenCodeTextAdapter(
        model="fake-model",
        temperature=0.0,
        timeout_sec=10,
    )
    monkeypatch.setattr(backend, "_get_service", lambda: _FakeService())
    res = backend.request_audit_patch({"round": 1, "blocking": []})
    assert res == {"abstain": True}
    assert len(captured_reqs) == 1
    assert captured_reqs[0].reasoning_effort == "low"

    # Configurable via env override.
    monkeypatch.setenv("STEP01_V2_AUDIT_REPAIR_REASONING_EFFORT", "medium")
    backend.request_audit_patch({"round": 2, "blocking": []})
    assert captured_reqs[1].reasoning_effort == "medium"


def test_r9_6_1_run11_noop_echo_patch_records_returned_and_noop_operations():
    """Run 11 counterexample: 5 echoed no-op operations must record returned=5, effective=0, noop=5."""
    ir, plan = fresh_director2()
    ir = deepcopy(ir)
    while len(ir["shots"]) < 3:
        extra = deepcopy(ir["shots"][-1])
        extra["speech"] = []
        ir["shots"].append(extra)

    def _echo_noop_patch(packet: dict) -> dict:
        ops = []
        # Echo back exact unchanged values for up to 5 allowed paths (or repeat across shots).
        for up in packet["allowed_updates"]:
            if up.endswith(".visual_note"):
                if "shots[0].frames.first" in up:
                    val = packet["target_shots"]["shots[0]"]["frames"]["first"]["visual_note"]
                elif "shots[0].frames.last" in up:
                    val = packet["target_shots"]["shots[0]"]["frames"]["last"]["visual_note"]
                elif "shots[1].frames.first" in up:
                    val = packet["target_shots"]["shots[1]"]["frames"]["first"]["visual_note"]
                elif "shots[1].frames.last" in up:
                    val = packet["target_shots"]["shots[1]"]["frames"]["last"]["visual_note"]
                elif "shots[2].frames.first" in up:
                    val = packet["target_shots"]["shots[2]"]["frames"]["first"]["visual_note"]
                else:
                    continue
                ops.append({"path": up, "value": deepcopy(val)})
        return {"operations": ops[:5]}

    repair = DirectorRepair(ir, plan, request_compile_patch=None, request_audit_patch=_echo_noop_patch, audit_limit=2)
    compiled = repair.compile_initial()
    rev, _ = _projection_revision(compiled)
    blocking = [
        {"code": "VISUAL_DETAIL", "severity": "visual_risk", "shot_id": 1, "entity_id": "e1", "field_path": "ff_desc",
         "source_revision": rev, "repair_targets": [{"shot_id": 1, "field_path": "ff_desc"}]},
        {"code": "VISUAL_DETAIL", "severity": "visual_risk", "shot_id": 1, "entity_id": "e2", "field_path": "lf_desc",
         "source_revision": rev, "repair_targets": [{"shot_id": 1, "field_path": "lf_desc"}]},
        {"code": "VISUAL_DETAIL", "severity": "visual_risk", "shot_id": 2, "entity_id": "e3", "field_path": "ff_desc",
         "source_revision": rev, "repair_targets": [{"shot_id": 2, "field_path": "ff_desc"}]},
        {"code": "VISUAL_DETAIL", "severity": "visual_risk", "shot_id": 2, "entity_id": "e4", "field_path": "lf_desc",
         "source_revision": rev, "repair_targets": [{"shot_id": 2, "field_path": "lf_desc"}]},
        {"code": "VISUAL_DETAIL", "severity": "visual_risk", "shot_id": 3, "entity_id": "e5", "field_path": "ff_desc",
         "source_revision": rev, "repair_targets": [{"shot_id": 3, "field_path": "ff_desc"}]},
    ]
    updated, outcomes, acct = repair.repair_audit_batches(
        compiled, blocking, round_no=1, require_source_revision=True,
    )
    assert updated is None
    assert all(o["status"] == "rolled_back" for o in outcomes)
    assert acct["operations_returned"] == 5
    assert acct["operations_effective"] == 0
    assert acct["noop_operations"] == 5
    assert repair.last_batch_effect["noop_operations"] == 5


# ---------------------------------------------------------------------------
# R9.6-2: Implicit flashback premature return detection (zero regex)
# ---------------------------------------------------------------------------

def test_r9_6_2_detects_premature_return_without_explicit_span():
    ir, _plan = fresh_director2()
    ir = deepcopy(ir)
    while len(ir["shots"]) < 4:
        extra = deepcopy(ir["shots"][-1])
        extra["speech"] = []
        ir["shots"].append(extra)
    ir["spaces"].append({"id": "fb_study", "kind": "area", "regions": [{"id": "desk"}]})
    ir["flashbacks"] = [{"id": "fb_past", "initial": deepcopy(ir["initial"])}]

    # Shot 0: present (orig space), Shot 1: fb_past (fb_study), Shot 2: present BUT still framing fb_study!
    orig_space = ir["shots"][0]["frames"]["last"]["framing"]["space_id"]
    ir["shots"][0]["timeline"] = "present"
    ir["shots"][0]["frames"]["last"]["framing"]["space_id"] = orig_space
    ir["shots"][1]["timeline"] = "fb_past"
    ir["shots"][1]["frames"]["first"]["framing"]["space_id"] = "fb_study"
    ir["shots"][1]["frames"]["last"]["framing"]["space_id"] = "fb_study"
    ir["shots"][2]["timeline"] = "present"
    ir["shots"][2]["frames"]["first"]["framing"]["space_id"] = "fb_study"

    issues = compiler_mod.validate_flashback_spans(ir)
    assert any(it["code"] == "FLASHBACK_PREMATURE_RETURN" and it["shot_index"] == 2 for it in issues)

    # Positive control: shot 2 returns cleanly to orig_space -> zero issues.
    ir_ok = deepcopy(ir)
    ir_ok["shots"][2]["frames"]["first"]["framing"]["space_id"] = orig_space
    assert compiler_mod.validate_flashback_spans(ir_ok) == []


# ---------------------------------------------------------------------------
# R9.6-3: BLOCK director_ir.blocked.json non-empty fallback from sidecars
# ---------------------------------------------------------------------------

def test_r9_6_3_blocked_ir_falls_back_to_commit_and_audit_sidecars(tmp_path: Path):
    ir, plan = fresh_director2()

    def _stub_author(**_kw):
        return deepcopy(ir)

    def _stub_block_empty_revs(compiled_script, _repair=None, **_kw):
        # Simulate BLOCK summary missing script_revision & audit_input_revision,
        # with sidecars already written on disk.
        (tmp_path / "step01_commit.json").write_text(
            json.dumps({"status": "BLOCK", "script_revision": "sidecar-script-rev"}), encoding="utf-8",
        )
        (tmp_path / "step01_audit.blocked.json").write_text(
            json.dumps({"input_revision": "sidecar-audit-rev"}), encoding="utf-8",
        )
        return (compiled_script, {"status": "BLOCK", "run_id": "run-r96", "blocking": []})

    res = prod_mod.run_v2_chapter_pipeline(
        identity=ir["identity"],
        novel_text="R9.6身份兜底测试原文",
        chapter_dir=tmp_path,
        plan=plan,
        author_fn=_stub_author,
        commit_fn=_stub_block_empty_revs,
        max_total_calls=13,
        author_retries=0,
        compile_limit=4,
        audit_limit=2,
        verify_next_handoff=False,
    )
    assert res["status"] == "BLOCK"
    payload = json.loads(Path(res["blocked_ir_path"]).read_text(encoding="utf-8"))
    assert payload["script_revision"] == "sidecar-script-rev"
    assert payload["audit_input_revision"] == "sidecar-audit-rev"
    assert payload["run_id"] == "run-r96"
