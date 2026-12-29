"""Offline regression tests for Step01 V2 R9.1 Batch 2 (WP3, WP4, WP7, cross-author session).

Covers:
- WP3: Reject fabricated evidence and stale source_revision even with original_code.
- WP3: Enforce (entity_kind, entity_id) when actor and prop share the same ID.
- WP4: Grouped repair refreshes source_revision for unaffected groups after group 1
  succeeds, and marks impacted groups needs_rediagnosis when observed state changed.
- WP7: Compat commit callback without post_publish_hook rolls back on non-COMMITTED.
- Cross-author CompileRepairSession prevents duplicate compile-patch calls across attempts.
"""
from __future__ import annotations

from copy import deepcopy

from step01_v2 import authoring as auth_mod
from step01_v2.compiler import SpatialIrError
from step01_v2.repair import DirectorRepair
from tests.step01_v2._factories import fresh_director2


def _make_prop_continuity_issue(compiled: dict, *, evidence: str, source_revision: str | None = None, original_code: str | None = None) -> dict:
    shot = compiled["shots"][0]
    prop_rows = shot.get("frame_prop_states", {}).get("lf") or []
    prop_id = prop_rows[0]["id"] if prop_rows else ""
    issue = {
        "code": "PROP_CONTINUITY",
        "severity": "blocking",
        "shot_id": 1,
        "frame_id": "lf",
        "entity_id": prop_id,
        "field_path": "frame_prop_states.lf[0]",
        "evidence": evidence,
        "repair_targets": [],
    }
    if source_revision is not None:
        issue["source_revision"] = source_revision
    if original_code is not None:
        issue["original_code"] = original_code
    return issue


def test_r9_1_wp3_rejects_fabricated_evidence_and_stale_original_code():
    ir, plan = fresh_director2()
    repair = DirectorRepair(
        ir,
        plan,
        request_compile_patch=lambda _pkt: {"abstain": True},
        request_audit_patch=lambda _pkt: {"abstain": True},
    )
    compiled = repair.compile_initial()
    compiled["revision"] = "rev-current"
    prop_rows = compiled["shots"][0].get("frame_prop_states", {}).get("lf") or []
    assert prop_rows, "fixture must have frame_prop_states.lf[0]"
    prop_id = prop_rows[0]["id"]

    # 1. Valid evidence grounded in projected entity + current revision -> allowed.
    valid_issue = _make_prop_continuity_issue(
        compiled, evidence=f"prop {prop_id} state mismatch on lf", source_revision="rev-current",
    )
    assert repair.has_authorized_targets(compiled, [valid_issue], require_source_revision=True) is True

    # 2. Fabricated evidence not grounded in projection -> rejected.
    fake_ev = _make_prop_continuity_issue(
        compiled, evidence="nonexistent", source_revision="rev-current",
    )
    assert repair.has_authorized_targets(compiled, [fake_ev], require_source_revision=True) is False

    # 3. Stale source_revision even with original_code set -> rejected.
    stale_orig = _make_prop_continuity_issue(
        compiled,
        evidence=f"prop {prop_id} state mismatch on lf",
        source_revision="rev-stale",
        original_code="PROP_CONTINUITY",
    )
    assert repair.has_authorized_targets(compiled, [stale_orig], require_source_revision=True) is False


def test_r9_1_wp3_single_shot_auth_enforces_entity_kind_on_id_collision():
    """When actor 'guest' and prop 'guest' share the same ID, a prop repair cannot mutate actor 'guest'."""
    orig_shot = {
        "duration_ms": 3000,
        "segments": [{"end_ms": 3000, "motion": "standing"}],
        "frames": {
            "first": {
                "framing": {"space_id": "room", "coverage": "full"},
                "visual_note": "start",
                "events": [],
            },
            "last": {
                "framing": {"space_id": "room", "coverage": "full"},
                "visual_note": "end",
                "events": [
                    {"op": "set_prop", "prop_id": "guest", "to": {"state": "placed", "location": {"space_id": "room", "region_id": "desk"}}, "basis": "placed"},
                    {"op": "move", "actor_id": "guest", "to": {"space_id": "room", "region_id": "door"}, "basis": "walks"},
                ],
            },
        },
    }
    exc = SpatialIrError(
        "INVALID_PROP_STATE",
        "shots[0].frames.last.events[0]",
        "prop 'guest' invalid state",
        entity_id="guest",
    )

    # Mutating both prop 'guest' AND actor 'guest' must be rejected.
    cand_bad = deepcopy(orig_shot)
    cand_bad["frames"]["last"]["events"][0]["to"] = {"state": "placed", "location": {"space_id": "room", "region_id": "shelf"}}
    cand_bad["frames"]["last"]["events"][1]["to"] = {"space_id": "room", "region_id": "window"}
    try:
        auth_mod._validate_single_shot_patch(orig_shot, {"shot_index": 0, "shot": cand_bad}, 0, exc)
        raise AssertionError("Expected LOCAL_REPAIR_REJECTED when actor 'guest' was mutated during prop 'guest' repair")
    except SpatialIrError as caught:
        assert caught.code == "LOCAL_REPAIR_REJECTED"
        assert "prop:guest" in str(caught)

    # Mutating ONLY prop 'guest' while leaving actor 'guest' intact must be accepted.
    cand_ok = deepcopy(orig_shot)
    cand_ok["frames"]["last"]["events"][0]["to"] = {"state": "placed", "location": {"space_id": "room", "region_id": "shelf"}}
    validated = auth_mod._validate_single_shot_patch(orig_shot, {"shot_index": 0, "shot": cand_ok}, 0, exc)
    assert validated["frames"]["last"]["events"][1] == orig_shot["frames"]["last"]["events"][1]


def test_r9_1_wp4_grouped_repair_refreshes_unaffected_group_after_group1_accept():
    """After group 1 succeeds and changes revision, unaffected group 2 still gets refreshed and runs."""
    ir, plan = fresh_director2()
    patch_calls: list[dict] = []

    def _audit_patch(packet):
        patch_calls.append(packet)
        allowed = packet.get("allowed_updates") or []
        updates = []
        for path in allowed:
            if path.endswith("visual_note"):
                updates.append({"path": path, "value": f"updated-{len(patch_calls)}"})
                break
        if not updates:
            return {"abstain": True}
        return {"operations": updates}

    repair = DirectorRepair(
        ir,
        plan,
        request_compile_patch=lambda _pkt: {"abstain": True},
        request_audit_patch=_audit_patch,
        audit_limit=2,
    )
    compiled = repair.compile_initial()
    assert len(compiled["shots"]) >= 2
    rev = compiled.get("revision") or compiled.get("script_revision") or "rev-b"
    if not compiled.get("revision"):
        from shared.quality_gate import compute_script_revision
        rev = compute_script_revision(compiled)

    blocking = [
        {
            "code": "VISUAL_DETAIL",
            "severity": "blocking",
            "shot_id": 1,
            "entity_id": "ent_a",
            "field_path": "ff_desc",
            "source_revision": rev,
            "repair_targets": [{"shot_id": 1, "field_path": "ff_desc"}],
        },
        {
            "code": "VISUAL_DETAIL",
            "severity": "blocking",
            "shot_id": 2,
            "entity_id": "ent_b",
            "field_path": "ff_desc",
            "source_revision": rev,
            "repair_targets": [{"shot_id": 2, "field_path": "ff_desc"}],
        },
    ]

    updated, outcomes = repair.repair_audit_groups(
        compiled, blocking, round_no=1, require_source_revision=True,
    )
    assert updated is not None
    assert len(patch_calls) == 2
    assert [o["status"] for o in outcomes] == ["accepted", "accepted"]


def test_r9_1_wp7_compat_commit_callback_rolls_back_on_non_committed(monkeypatch, tmp_path):
    """Compat commit_cb without post_publish_hook MUST rollback (never commit) on non-COMMITTED."""
    from shared import publish_txn as ptxn_mod
    from step01_v2 import production as prod_mod

    txn_events: list[str] = []

    class _FakeTxn:
        def __init__(self, *_a, **_kw):
            pass

        def __enter__(self):
            txn_events.append("enter")
            return self

        def __exit__(self, exc_type, _exc, _tb):
            txn_events.append(f"exit:{exc_type is not None}")
            return False

        def commit(self):
            txn_events.append("commit")

        def rollback(self, _reason=""):
            txn_events.append("rollback")
            return []

    monkeypatch.setattr(ptxn_mod, "PublishTransaction", _FakeTxn)
    ir, plan = fresh_director2()
    identity = dict(ir["identity"])

    def _compat_commit(script, novel_text, plan, bind_identity, prior_handoff_revision, director_repair, audit_model):
        return script, {"status": "BLOCK", "revision": "rev-blocked"}

    res = prod_mod.run_v2_chapter_pipeline(
        identity=identity,
        novel_text="测试正文。",
        chapter_dir=tmp_path,
        plan=plan,
        author_fn=lambda **_kw: deepcopy(ir),
        compile_patch_fn=lambda _pkt: {"abstain": True},
        audit_patch_fn=lambda _pkt: {"abstain": True},
        commit_fn=_compat_commit,
        verify_next_handoff=False,
        max_total_calls=5,
    )
    assert res["status"] == "BLOCK"
    assert "rollback" in txn_events
    assert "commit" not in txn_events


def test_r9_1_wp4_grouped_repair_marks_impacted_group_needs_rediagnosis():
    """When group 1 mutates the exact leaf referenced by group 2, group 2 is marked needs_rediagnosis."""
    ir, plan = fresh_director2()
    patch_calls: list[dict] = []

    def _audit_patch(packet):
        patch_calls.append(packet)
        allowed = packet.get("allowed_updates") or []
        for path in allowed:
            if path.endswith("visual_note"):
                return {"operations": [{"path": path, "value": "changed-by-group-1"}]}
        return {"abstain": True}

    repair = DirectorRepair(
        ir,
        plan,
        request_compile_patch=lambda _pkt: {"abstain": True},
        request_audit_patch=_audit_patch,
        audit_limit=2,
    )
    compiled = repair.compile_initial()
    from shared.quality_gate import compute_script_revision

    rev = compiled.get("revision") or compute_script_revision(compiled)
    # Two distinct entity groups both pointing at shot 1 ff_desc.
    blocking = [
        {
            "code": "VISUAL_DETAIL",
            "severity": "blocking",
            "shot_id": 1,
            "entity_id": "ent_a",
            "field_path": "ff_desc",
            "source_revision": rev,
            "repair_targets": [{"shot_id": 1, "field_path": "ff_desc"}],
        },
        {
            "code": "VISUAL_DETAIL",
            "severity": "blocking",
            "shot_id": 1,
            "entity_id": "ent_b",
            "field_path": "ff_desc",
            "source_revision": rev,
            "repair_targets": [{"shot_id": 1, "field_path": "ff_desc"}],
        },
    ]

    updated, outcomes = repair.repair_audit_groups(
        compiled, blocking, round_no=1, require_source_revision=True,
    )
    assert updated is not None
    assert len(patch_calls) == 1
    assert [o["status"] for o in outcomes] == ["accepted", "needs_rediagnosis"]


def test_r9_1_wp7_publish_txn_failure_restores_manifest_and_writes_sidecar(tmp_path):
    """Real PublishTransaction rollback restores prior committed files byte-for-byte."""
    import json
    from shared.publish_txn import PublishTransaction

    manifest_path = tmp_path / "step01_commit.json"
    ir_path = tmp_path / "director_ir.json"
    orig_manifest = json.dumps({"status": "COMMITTED", "revision": "rev-old"}, ensure_ascii=False).encode("utf-8")
    orig_ir = json.dumps({"ir": "old"}, ensure_ascii=False).encode("utf-8")
    manifest_path.write_bytes(orig_manifest)
    ir_path.write_bytes(orig_ir)

    with PublishTransaction(tmp_path) as txn:
        manifest_path.write_bytes(json.dumps({"status": "COMMITTED", "revision": "rev-new"}).encode("utf-8"))
        ir_path.write_bytes(json.dumps({"ir": "new"}).encode("utf-8"))
        txn.rollback("injected V2 readback failure")

    assert manifest_path.read_bytes() == orig_manifest
    assert ir_path.read_bytes() == orig_ir


def test_r9_1_cross_author_compile_session_prevents_duplicate_patch(tmp_path):
    """When author retry returns the exact same uncompiled IR, CompileRepairSession blocks duplicate patch calls."""
    from step01_v2 import production as prod_mod

    ir, plan = fresh_director2()
    # Inject a deterministic speaker/intent error so compile repair is invoked.
    bad_ir = deepcopy(ir)
    bad_ir["shots"][0]["frames"]["first"]["intent"] = {"visible_actors": ["ghost_actor"]}
    author_calls: list[int] = []
    compile_calls: list[dict] = []

    def _author(**_kw):
        author_calls.append(1)
        return deepcopy(bad_ir)

    def _compile_patch(packet):
        compile_calls.append(packet)
        return {"abstain": True}

    try:
        prod_mod.run_v2_chapter_pipeline(
            identity=dict(ir["identity"]),
            novel_text="测试正文。",
            chapter_dir=tmp_path,
            plan=plan,
            author_fn=_author,
            compile_patch_fn=_compile_patch,
            audit_patch_fn=lambda _pkt: {"abstain": True},
            commit_fn=lambda s, *a, **k: (s, {"status": "BLOCK", "revision": ""}),
            author_retries=1,
            compile_limit=2,
            max_total_calls=10,
            verify_next_handoff=False,
        )
    except Exception:
        pass

    assert len(author_calls) == 2
    assert len(compile_calls) <= 1


def test_r9_1_wp7_commit_publish_readback_failure_preserves_manifest_and_writes_sidecar(monkeypatch, tmp_path):
    """End-to-end _commit_step01_outputs publish failure rolls back formal files byte-for-byte and writes sidecar."""
    import json
    from shared.json_io import atomic_dump_json
    from step01_script_gen.orchestrator import commit as commit_mod
    from step01_script_gen.orchestrator import final_audit as final_audit_mod
    from step01_script_gen.orchestrator import runtime as rt_mod

    manifest_path = tmp_path / "step01_commit.json"
    ir_path = tmp_path / "director_ir.json"
    handoff_path = tmp_path / "director_handoff.json"
    orig_manifest = json.dumps({"status": "COMMITTED", "revision": "rev-prior"}, ensure_ascii=False).encode("utf-8")
    orig_ir = json.dumps({"schema": "director_ir/2", "marker": "old"}, ensure_ascii=False).encode("utf-8")
    orig_handoff = json.dumps({"schema": "handoff/2", "marker": "old"}, ensure_ascii=False).encode("utf-8")
    manifest_path.write_bytes(orig_manifest)
    ir_path.write_bytes(orig_ir)
    handoff_path.write_bytes(orig_handoff)

    script = {"title": "t", "shots": [{"index": 1, "duration_sec": 3.0, "ff_desc": "a", "lf_desc": "b", "motion_desc": "c", "prompt": "d", "subtitle": ""}], "revision": "rev-new"}
    quality = {"status": "pass", "blocking": [], "issues": [], "checker_failed": False}

    monkeypatch.setattr(rt_mod, "CHAPTER_DIR", tmp_path)
    monkeypatch.setattr(rt_mod, "OUTPUT_FILE", tmp_path / "script_result.json")
    monkeypatch.setattr(rt_mod, "NOVEL_CHAPTER", 1)
    monkeypatch.setattr(final_audit_mod, "_clear_staged_dir", lambda: None)
    monkeypatch.setattr(commit_mod, "_prepare_audit_context", lambda *_a, **_kw: (quality, [], [], "id-1"))
    monkeypatch.setattr(commit_mod, "_stage_and_verify_outputs", lambda *_a, **_kw: None)
    monkeypatch.setattr(commit_mod, "_sync_adoption_receipt", lambda *_a, **_kw: {"ok": True})
    monkeypatch.setattr("shared.quality_gate.require_semantic_gate", lambda *_a, **_kw: None)
    monkeypatch.setattr("step01_script_gen.chapter_handoff.ensure_prior_handoff_ready", lambda *_a, **_kw: {"handoff": None})
    monkeypatch.setattr("step01_script_gen.chapter_handoff.export_handoff", lambda *_a, **_kw: {"ok": True})
    monkeypatch.setattr("shared.quality_gate.build_step01_commit_manifest", lambda **_kw: {"status": "COMMITTED", "revision": "rev-new"})
    monkeypatch.setattr("shared.quality_gate.write_step01_commit_manifest", lambda d, m: atomic_dump_json(d / "step01_commit.json", m))
    monkeypatch.setattr("shared.quality_gate.verify_step01_commit_manifest", lambda *_a, **_kw: None)

    def _failing_hook(*, chapter_dir, saved_script, revision, summary):
        (chapter_dir / "director_ir.json").write_bytes(b'{"marker":"corrupted"}')
        (chapter_dir / "director_handoff.json").write_bytes(b'{"marker":"corrupted"}')
        raise RuntimeError("injected V2 readback failure")

    def _fake_audit_pass(cur_script, *_a, **_kw):
        from shared.quality_gate import compute_script_revision
        cur_rev = compute_script_revision(cur_script)
        cur_audit = {"status": "ok", "issues": [], "input_revision": cur_rev}
        return (cur_audit, cur_script, quality, [], [], "id-1", False, "", False, None, None, None)

    monkeypatch.setattr(commit_mod, "_resolve_or_run_audit_pass", _fake_audit_pass)
    monkeypatch.setattr(
        "shared.speech_execution.gate_problems",
        lambda *_a, **_kw: ({}, []),
    )

    _, summary = commit_mod._commit_step01_outputs(
        script,
        "测试正文。",
        bind_identity=False,
        prior_handoff_revision="rev-prior",
        post_publish_hook=_failing_hook,
    )

    assert summary["status"] == "BLOCK"
    assert summary.get("publish_failed") is True
    assert manifest_path.read_bytes() == orig_manifest
    assert ir_path.read_bytes() == orig_ir
    assert handoff_path.read_bytes() == orig_handoff
    sidecar = tmp_path / "step01_commit_publish_failed.json"
    assert sidecar.exists()
    data = json.loads(sidecar.read_text(encoding="utf-8"))
    assert data["status"] == "PUBLISH_FAILED"
    assert "injected V2 readback failure" in data["detail"]


def test_r9_1_wp7_recover_pending_restores_interrupted_v2_bundle(tmp_path):
    """recover_pending() restores formal V1+V2 files after an interrupted PublishTransaction."""
    import json
    from shared.publish_txn import LOCK_NAME, PublishTransaction, recover_pending

    manifest_path = tmp_path / "step01_commit.json"
    ir_path = tmp_path / "director_ir.json"
    handoff_path = tmp_path / "director_handoff.json"
    orig_manifest = json.dumps({"status": "COMMITTED", "revision": "rev-base"}).encode("utf-8")
    orig_ir = json.dumps({"ir": "base"}).encode("utf-8")
    orig_handoff = json.dumps({"handoff": "base"}).encode("utf-8")
    manifest_path.write_bytes(orig_manifest)
    ir_path.write_bytes(orig_ir)
    handoff_path.write_bytes(orig_handoff)

    txn = PublishTransaction(tmp_path, label="crash-sim")
    txn.begin()
    # Simulate mid-publish partial writes before process crash.
    manifest_path.write_bytes(b'{"status":"PARTIAL"}')
    ir_path.write_bytes(b'{"ir":"partial"}')
    handoff_path.write_bytes(b'{"handoff":"partial"}')
    # Simulate dead holder releasing OS lock file.
    lock_file = tmp_path / LOCK_NAME
    if lock_file.exists():
        lock_file.unlink()

    rec = recover_pending(tmp_path)
    assert rec["ok"] is True
    assert rec["state"] == "recovered"
    assert manifest_path.read_bytes() == orig_manifest
    assert ir_path.read_bytes() == orig_ir
    assert handoff_path.read_bytes() == orig_handoff


def test_r9_1_wp8_auto114_125_full_pipeline_zero_call_block(tmp_path):
    """Frozen auto114-125 spoken plan fails fast in run_v2_chapter_pipeline with 0 model calls."""
    from step01_v2 import production as prod_mod
    from tests.step01_v2._factories import load_r9_frozen_fixture

    fx = load_r9_frozen_fixture("auto114_125_unexecutable_spoken_plan.json")
    exp = fx["expected"]

    def _forbid(*_a, **_kw):
        raise AssertionError("No Author/compile/audit/commit callback may run for unexecutable frozen plan")

    res = prod_mod.run_v2_chapter_pipeline(
        identity=fx["identity"],
        novel_text=fx["novel_text"],
        chapter_dir=tmp_path,
        plan=fx["plan"],
        author_fn=_forbid,
        compile_patch_fn=_forbid,
        audit_patch_fn=_forbid,
        commit_fn=_forbid,
        verify_next_handoff=False,
        max_total_calls=13,
    )
    assert res["status"] == exp["status"]
    assert res["replan_required_in_frozen_mode"] is exp["replan_required_in_frozen_mode"]
    assert res["call_counters"]["author_attempts"] == exp["author_calls"]
    assert res["call_counters"]["compile_patch_calls"] == exp["compile_patch_calls"]
    assert res["call_counters"]["total_model_calls"] == exp["total_calls"]


def test_r9_1_1_wp3_rejects_empty_evidence_forged_cross_shot_target():
    """Explicit repair_targets pointing to another shot with empty evidence MUST be rejected."""
    from step01_v2.repair import DirectorRepair
    from tests.step01_v2._factories import fresh_director2

    ir, plan = fresh_director2()
    called = []
    repair = DirectorRepair(
        ir,
        plan,
        request_compile_patch=lambda _pkt: {"abstain": True},
        request_audit_patch=lambda pkt: (called.append(pkt), {"abstain": True})[1],
    )
    compiled = repair.compile_initial()
    compiled["revision"] = "rev-cross-shot"
    forged_issue = {
        "code": "MODEL_AUDIT_MOTION_MISMATCH",
        "severity": "visual_risk",
        "shot_id": 1,
        "field_path": "motion_desc",
        "evidence": "",
        "repair_targets": [{"shot_id": "2", "field_path": "motion_desc"}],
        "repairable": True,
        "source_revision": "rev-cross-shot",
    }
    res = repair.repair_audit_candidate(
        compiled, [forged_issue], round_no=1, require_source_revision=True,
    )
    assert res is None
    assert repair.last_rejection == "no_executable_audit_targets"
    assert called == []


def test_r9_1_1_wp3_rejects_raw_planning_issue_without_return_path_on_direct_repair():
    """Raw planning-layer issue (no pre-stamped return_path) with motion_desc target is rejected."""
    from step01_v2.repair import DirectorRepair
    from tests.step01_v2._factories import fresh_director2, load_r9_frozen_fixture

    fx = load_r9_frozen_fixture("auto066_f3_carrier_mismatch.json")
    ir, plan = fresh_director2()
    called = []
    repair = DirectorRepair(
        ir,
        plan,
        request_compile_patch=lambda _pkt: {"abstain": True},
        request_audit_patch=lambda pkt: (called.append(pkt), {"abstain": True})[1],
    )
    compiled = repair.compile_initial()
    compiled["revision"] = "rev-raw-f3"
    raw_f3 = {
        **fx["issue"],
        "shot_id": 1,
        "related_shot_ids": [1],
        "repair_targets": [{"shot_id": "1", "field_path": "motion_desc"}],
        "repairable": False,
        "source_revision": "rev-raw-f3",
    }
    raw_f3.pop("return_path", None)
    res = repair.repair_audit_candidate(
        compiled, [raw_f3], round_no=1, require_source_revision=True,
    )
    assert res is None
    assert repair.last_rejection == "no_executable_audit_targets"
    assert called == []
