"""Offline regression tests for Step01 V2 R9.2.7 (dataclass framing diag & cur_sha-scoped seen_issues)."""
from __future__ import annotations

from copy import deepcopy

import pytest

from step01_v2 import authoring as auth_mod
from step01_v2 import chapter as chapter_mod
from step01_v2.compiler import SpatialIrError
from tests.step01_v2._factories import fresh_director2


def test_r9_2_7_speaker_visibility_unknown_reports_real_cam_space_and_location():
    """SPEAKER_VISIBILITY_CONFLICT (view == 'unknown') must report real camera space and 'space/region' (never '?')."""
    ir, plan = fresh_director2()
    bad = deepcopy(ir)
    # Find a shot with spoken speech and frame an unrelated space so view == 'unknown'.
    target_idx = next(i for i, sh in enumerate(bad["shots"]) if sh.get("speech"))
    bad["spaces"].append({"id": "other_room", "kind": "area", "regions": [{"id": "corner"}]})
    sh = bad["shots"][target_idx]
    sh["speech"][0]["speaker_visibility"] = "on_screen"
    sh["speech"][0]["mouth_visibility"] = "visible"
    sh["speech"][0]["sync_requirement"] = "precise"
    for fkey in ("first", "last"):
        sh["frames"][fkey]["framing"] = {"space_id": "other_room", "coverage": "full"}
    for smp in sh["frames"].get("samples") or []:
        smp["framing"] = {"space_id": "other_room", "coverage": "full"}

    with pytest.raises(SpatialIrError) as exc_info:
        chapter_mod.compile_chapter(bad, plan)

    err = exc_info.value
    assert err.code == "SPEAKER_VISIBILITY_CONFLICT"
    msg = str(err)
    assert "camera frames space '?'" not in msg
    assert "camera frames space 'other_room'" in msg
    assert "emit a 'move' event" not in msg
    assert "events are not authorized" in msg
    assert "/" in msg


def test_r9_2_7_seen_issues_scoped_by_cur_sha_across_author_attempts():
    """Same CompileRepairSession blocks duplicate issue on identical IR, but allows repair on a fresh IR."""
    ir, plan = fresh_director2()
    session = auth_mod.CompileRepairSession()

    # Build two distinct IRs (different visual_note => different cur_sha) with the same missing actor error.
    ir_a = deepcopy(ir)
    ir_a["actors"].append({"id": "new_guest", "name": "新客"})
    ir_a["initial"]["actors"]["new_guest"] = {"state": "absent"}
    ir_a["shots"][1]["frames"]["first"]["intent"] = {"visible_actors": ["new_guest"]}

    ir_b = deepcopy(ir_a)
    ir_b["shots"][0]["frames"]["first"]["visual_note"] += "（不同IR）"

    calls: list[dict] = []

    def _enter_patch(packet):
        calls.append(packet)
        fixed = deepcopy(packet["shot"])
        sp_id = fixed["frames"]["first"]["framing"]["space_id"]
        reg_id = next(s["regions"][0]["id"] for s in ir_a["spaces"] if s["id"] == sp_id)
        fixed["frames"]["first"]["events"] = list(fixed["frames"]["first"].get("events") or []) + [
            {"op": "enter", "actor_id": "new_guest", "to": {"space_id": sp_id, "region_id": reg_id}, "basis": "enters"},
        ]
        return {"shot_index": packet["shot_index"], "shot": fixed}

    # First IR repairs cleanly.
    comp_a, _ = auth_mod.compile_with_local_repair(ir_a, plan, _enter_patch, limit=2, session=session)
    assert comp_a is not None
    assert len(calls) == 1

    # Fresh IR with different cur_sha MUST still be allowed to repair the same path (NOT blocked as duplicate_issue).
    comp_b, _ = auth_mod.compile_with_local_repair(ir_b, plan, _enter_patch, limit=2, session=session)
    assert comp_b is not None
    assert len(calls) == 2

    # Same IR (identical cur_sha) hitting the same issue after patch fails to change anything -> blocked as duplicate.
    def _noop_abstain(_packet):
        return {"abstain": True}

    with pytest.raises(SpatialIrError):
        auth_mod.compile_with_local_repair(ir_a, plan, _noop_abstain, limit=2, session=session)
