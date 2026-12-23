"""Targeted offline regression tests for R9 Batch 3 (R9-B3-1, R9-B3-2, R9-B3-3)."""
from __future__ import annotations

from copy import deepcopy

import pytest

from shared.publish_txn import (
    DIRECTOR_HANDOFF_FILENAME,
    DIRECTOR_IR_FILENAME,
    LEGACY_OPTIONAL_PUBLISH_FILES,
    LOCK_NAME,
    PUBLISH_FILES,
    PublishTransaction,
)
from shared.quality_gate import compute_script_revision
from step01_v2.authoring import AUTHOR_PROMPT, compile_with_local_repair
from step01_v2.chapter import compile_chapter
from step01_v2.compiler import SpatialIrError
from step01_v2.repair import DirectorRepair
from tests.step01_v2.test_chapter import _director2


def _fresh_director2():
    ir, plan = _director2()
    return deepcopy(ir), deepcopy(plan)


# ---------------------------------------------------------------------------
# R9-B3-1: result_states prop.actor_id fix, strict validation & single-shot repair
# ---------------------------------------------------------------------------


def test_r9_b3_1_result_states_prop_holder_uses_actor_id_and_emits_entity_id():
    ir, plan = _fresh_director2()
    # In area.json initial state, 'folder' is held by 'staff'.
    ir["shots"][0]["frames"]["first"]["intent"] = {
        "result_states": [{"prop_id": "folder", "state": "held", "holder_id": "staff"}]
    }
    compiled = compile_chapter(ir, plan)
    assert len(compiled["shots"]) == len(ir["shots"])

    # Mismatched holder_id must raise INTENT_RESULT_STATE_MISMATCH (NOT AttributeError) with entity_id='folder'.
    ir_bad, plan_bad = _fresh_director2()
    ir_bad["shots"][0]["frames"]["first"]["intent"] = {
        "result_states": [{"prop_id": "folder", "state": "held", "holder_id": "guest"}]
    }
    with pytest.raises(SpatialIrError) as exc_info:
        compile_chapter(ir_bad, plan_bad)
    err = exc_info.value
    assert err.code == "INTENT_RESULT_STATE_MISMATCH"
    assert err.entity_id == "folder"
    assert err.as_dict().get("entity_id") == "folder"


@pytest.mark.parametrize(
    ("bad_entry", "expected_code"),
    [
        ({"actor_id": "staff", "absent": "yes"}, "INVALID_IR"),
        ({"actor_id": "staff", "absent": 1}, "INVALID_IR"),
        ({"actor_id": "staff", "space_id": "nonexistent_space"}, "INVALID_IR"),
        ({"actor_id": "staff", "space_id": "hall", "region_id": "table"}, "INVALID_IR"),
        ({"actor_id": "staff", "region_id": "nonexistent_region"}, "INVALID_IR"),
        ({"actor_id": "staff", "state": "held"}, "INVALID_IR"),
        ({"actor_id": "staff", "absent": True, "space_id": "hall"}, "INVALID_IR"),
        ({"prop_id": "folder", "absent": False}, "INVALID_IR"),
        ({"prop_id": "folder", "state": "floating"}, "INVALID_IR"),
        ({"prop_id": "folder", "holder_id": "ghost_actor"}, "UNKNOWN_REFERENCE"),
    ],
)
def test_r9_b3_1_result_states_rejects_invalid_types_and_unregistered_refs(bad_entry, expected_code):
    ir, plan = _fresh_director2()
    ir["shots"][0]["frames"]["first"]["intent"] = {"result_states": [bad_entry]}
    with pytest.raises(SpatialIrError) as exc_info:
        compile_chapter(ir, plan)
    assert exc_info.value.code == expected_code


def test_r9_b3_1_intent_result_state_mismatch_single_shot_repair_and_prompt():
    assert "result_states" in AUTHOR_PROMPT

    ir, plan = _fresh_director2()
    # Add a trailing shot asserting 'tray' is placed at hall/counter (currently at hall/bench).
    shot = deepcopy(ir["shots"][0])
    shot.pop("speech", None)
    shot["frames"]["first"]["events"] = []
    shot["frames"]["last"]["events"] = []
    shot["frames"]["samples"] = []
    shot["frames"]["last"]["intent"] = {
        "result_states": [{"prop_id": "tray", "state": "placed"}]
    }
    # Force mismatch by expecting tray to be held by staff.
    shot["frames"]["last"]["intent"]["result_states"] = [
        {"prop_id": "tray", "state": "held", "holder_id": "staff"}
    ]
    ir["shots"].append(shot)

    def good_patch(pkt):
        assert pkt["error"]["code"] == "INTENT_RESULT_STATE_MISMATCH"
        assert pkt["error"]["entity_id"] == "tray"
        fixed = deepcopy(pkt["shot"])
        fixed["frames"]["last"]["events"] = [
            {
                "op": "set_prop",
                "prop_id": "tray",
                "to": {"state": "held", "actor_id": "staff"},
                "basis": "staff picks up tray",
            }
        ]
        return {"shot_index": pkt["shot_index"], "shot": fixed}

    compiled, _updated = compile_with_local_repair(ir, plan, good_patch, limit=2)
    assert len(compiled["shots"]) == len(ir["shots"])

    # Unauthorized mutation of 'folder' while repairing 'tray' must be rejected.
    def bad_patch(pkt):
        fixed = deepcopy(pkt["shot"])
        fixed["frames"]["last"]["events"] = [
            {
                "op": "set_prop",
                "prop_id": "tray",
                "to": {"state": "held", "actor_id": "staff"},
                "basis": "staff picks up tray",
            },
            {
                "op": "set_prop",
                "prop_id": "folder",
                "to": {"state": "placed", "location": {"space_id": "hall", "region_id": "bench"}},
                "basis": "unauthorized folder move",
            },
        ]
        return {"shot_index": pkt["shot_index"], "shot": fixed}

    with pytest.raises(SpatialIrError) as reject_info:
        compile_with_local_repair(ir, plan, bad_patch, limit=2)
    assert reject_info.value.code == "LOCAL_REPAIR_REJECTED"


# ---------------------------------------------------------------------------
# R9-B3-2: repair_audit_groups require_source_revision & independent group accept/rollback
# ---------------------------------------------------------------------------


def test_r9_b3_2_repair_audit_groups_enforces_revision_and_isolates_group_failures():
    ir, plan = _fresh_director2()

    def group_patch(pkt):
        # Accept group for 'tray', abstain/fail for 'folder'.
        entities = {b.get("entity_id") for b in pkt.get("blocking", [])}
        if "tray" in entities:
            return {
                "operations": [
                    {
                        "path": "shots[0].frames.last.events",
                        "value": [
                            {
                                "op": "set_prop",
                                "prop_id": "tray",
                                "to": {"state": "placed", "location": {"space_id": "hall", "region_id": "counter"}},
                                "basis": "tray moved to counter",
                            }
                        ],
                    }
                ]
            }
        return {"abstain": True}

    repair = DirectorRepair(
        ir,
        plan,
        request_compile_patch=lambda _pkt: {"abstain": True},
        request_audit_patch=group_patch,
        audit_limit=2,
    )
    cand = repair.compile_initial()
    real_rev = compute_script_revision(cand)

    # Locate prop leaves in shot 1 lf.
    lf_props = cand["shots"][0]["frame_prop_states"]["lf"]
    tray_idx = next(i for i, r in enumerate(lf_props) if r.get("id") == "tray")
    folder_idx = next(i for i, r in enumerate(lf_props) if r.get("id") == "folder")

    tray_issue = {
        "code": "model_audit_PROP_CONTINUITY",
        "shot_id": 1,
        "frame_id": "lf",
        "entity_id": "tray",
        "field_path": f"frame_prop_states.lf[{tray_idx}].state",
        "evidence": "tray continuity mismatch",
        "repair_targets": [],
        "repairable": False,
    }
    folder_issue = {
        "code": "model_audit_PROP_CONTINUITY",
        "shot_id": 1,
        "frame_id": "lf",
        "entity_id": "folder",
        "field_path": f"frame_prop_states.lf[{folder_idx}].state",
        "evidence": "folder continuity mismatch",
        "repair_targets": [],
        "repairable": False,
    }

    # 1. With require_source_revision=True and missing source_revision, all groups are rejected.
    rejected_cand, rejected_outcomes = repair.repair_audit_groups(
        cand, [tray_issue, folder_issue], round_no=1, require_source_revision=True,
    )
    assert rejected_cand is None
    assert all(o["status"] == "rolled_back" for o in rejected_outcomes)

    # 2. With valid real_rev stamped, 'tray' group succeeds while 'folder' group rolls back independently.
    stamped = [{**tray_issue, "source_revision": real_rev}, {**folder_issue, "source_revision": real_rev}]
    updated, outcomes = repair.repair_audit_groups(
        cand, stamped, round_no=1, require_source_revision=True,
    )
    assert updated is not None
    by_entity = {o["entity_id"]: o["status"] for o in outcomes}
    assert by_entity.get("tray") == "accepted"
    assert by_entity.get("folder") == "rolled_back"


# ---------------------------------------------------------------------------
# R9-B3-3: V2 artifacts integrated into PublishTransaction & byte-exact rollback
# ---------------------------------------------------------------------------


def test_r9_b3_3_publish_transaction_rolls_back_all_formal_and_v2_files_byte_exact(tmp_path):
    assert DIRECTOR_IR_FILENAME in PUBLISH_FILES
    assert DIRECTOR_HANDOFF_FILENAME in PUBLISH_FILES
    assert DIRECTOR_IR_FILENAME in LEGACY_OPTIONAL_PUBLISH_FILES
    assert DIRECTOR_HANDOFF_FILENAME in LEGACY_OPTIONAL_PUBLISH_FILES

    # Seed pre-existing baseline bytes for EVERY file in PUBLISH_FILES (including chapter_handoff_state.json,
    # chapter_outline.cache.json, director_ir.json, and director_handoff.json).
    baseline: dict[str, bytes] = {}
    for idx, fname in enumerate(PUBLISH_FILES):
        raw = f'{{"file": "{fname}", "version": "baseline-{idx}"}}\n'.encode("utf-8")
        (tmp_path / fname).write_bytes(raw)
        baseline[fname] = raw

    txn = PublishTransaction(tmp_path, expected_old=None, label="r9-b3-3-fault-injection")
    txn.begin()
    assert (tmp_path / LOCK_NAME).is_file()
    try:
        for fname in PUBLISH_FILES:
            (tmp_path / fname).write_bytes(f'{{"file": "{fname}", "version": "corrupted-new"}}\n'.encode("utf-8"))
        raise RuntimeError("simulated post_publish_hook V2 verify failure")
    except RuntimeError:
        restored = txn.rollback("simulated V2 failure")
        assert len(restored) == len(PUBLISH_FILES)

    # Every single formal + V2 artifact must be restored byte-for-byte, and lock released.
    assert not (tmp_path / LOCK_NAME).exists()
    for fname, expected_bytes in baseline.items():
        assert (tmp_path / fname).read_bytes() == expected_bytes


def test_r9_b3_3_pipeline_post_publish_hook_wrapper_rollback_and_fail_closed(tmp_path):
    import json
    from step01_v2.production import DIRECTOR_IR_BLOCKED_FILENAME, run_v2_chapter_pipeline

    ir, plan = _fresh_director2()
    baseline: dict[str, bytes] = {}
    for idx, fname in enumerate(PUBLISH_FILES):
        raw = f'{{"file": "{fname}", "version": "orig-{idx}"}}\n'.encode("utf-8")
        (tmp_path / fname).write_bytes(raw)
        baseline[fname] = raw

    def real_like_commit(candidate, _novel_text, *, post_publish_hook=None, **_kw):
        with PublishTransaction(tmp_path, expected_old=None, label="r9-b3-3-integration") as txn:
            for fname in PUBLISH_FILES:
                if fname not in (DIRECTOR_IR_FILENAME, DIRECTOR_HANDOFF_FILENAME):
                    (tmp_path / fname).write_bytes(b'{"corrupted": true}\n')
            summary = {"status": "COMMITTED", "revision": "rev-hook-fault"}
            if callable(post_publish_hook):
                post_publish_hook(
                    chapter_dir=tmp_path,
                    saved_script=candidate,
                    revision="rev-hook-fault",
                    summary=summary,
                )
            txn.commit()
        return candidate, summary

    # 1. Forwarding **kwargs wrapper must NOT deadlock on PublishTransaction and must roll back all PUBLISH_FILES.
    with pytest.raises(Exception):
        run_v2_chapter_pipeline(
            identity=ir["identity"],
            novel_text="测试原文",
            chapter_dir=tmp_path,
            plan=plan,
            author_fn=lambda **_kw: deepcopy(ir),
            compile_patch_fn=lambda _pkt: {"abstain": True},
            commit_fn=lambda *a, **kw: real_like_commit(*a, **kw),
            verify_next_handoff=True,
        )

    assert not (tmp_path / LOCK_NAME).exists()
    for fname, expected_bytes in baseline.items():
        assert (tmp_path / fname).read_bytes() == expected_bytes
    blocked_file = tmp_path / DIRECTOR_IR_BLOCKED_FILENAME
    assert blocked_file.is_file()
    blocked_doc = json.loads(blocked_file.read_text(encoding="utf-8"))
    assert blocked_doc["script_revision"] == "rev-hook-fault"

    # 2. A commit_cb that explicitly declares post_publish_hook but silently ignores it must fail-closed.
    def silent_hook_ignorer(candidate, _novel_text, *, post_publish_hook=None, **_kw):
        return candidate, {"status": "COMMITTED", "revision": "rev-ignored"}

    with pytest.raises(RuntimeError, match="Single-transaction contract violation"):
        run_v2_chapter_pipeline(
            identity=ir["identity"],
            novel_text="测试原文",
            chapter_dir=tmp_path,
            plan=plan,
            author_fn=lambda **_kw: deepcopy(ir),
            compile_patch_fn=lambda _pkt: {"abstain": True},
            commit_fn=silent_hook_ignorer,
            verify_next_handoff=False,
        )
