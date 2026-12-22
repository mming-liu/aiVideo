"""Offline tests for Step01 V2-R0 (observability/blocked persistence) & V2-R1 (visibility & pre-audit gate)."""
from __future__ import annotations

import json
from copy import deepcopy

import pytest

from shared.plan_cache import plan_digest
from step01_v2.chapter import compile_chapter
from step01_v2.compiler import SpatialIrError
from step01_v2.production import (
    DIRECTOR_IR_BLOCKED_FILENAME,
    DIRECTOR_IR_FILENAME,
    run_v2_chapter_pipeline,
)
from step01_v2.repair import DirectorRepair
from tests.step01_v2.test_chapter import _director2


def test_v2_r0_block_persists_recoverable_snapshot_without_touching_official_ir(tmp_path):
    out_dir = tmp_path / "chapter_001_block"
    ir_base, plan = _director2()
    identity = {"book_name": "测试卷", "book_index": 1, "chapter_index": 1}
    ir_base["identity"] = deepcopy(identity)

    def stub_commit(candidate, novel_text, *, plan, bind_identity, prior_handoff_revision, director_repair, audit_model):
        res = director_repair.repair_audit_candidate(
            candidate,
            [
                {
                    "code": "model_audit_SUBJECT_MISSING_FROM_LAYOUT",
                    "shot_id": 1,
                    "repairable": True,
                    "repair_targets": [{"shot_id": 1, "field_path": "ff_desc"}],
                }
            ],
            round_no=1,
        )
        assert res is None
        assert director_repair.last_rejection == "model_abstained"
        return candidate, {"status": "BLOCK", "revision": "rev_blocked_r0"}

    result = run_v2_chapter_pipeline(
        identity=identity,
        novel_text="值班员甲问：“封条还在吗？”",
        chapter_dir=out_dir,
        plan=plan,
        author_fn=lambda **kw: deepcopy(ir_base),
        compile_patch_fn=lambda pkt: {"abstain": True},
        audit_patch_fn=lambda pkt: {"abstain": True},
        commit_fn=stub_commit,
    )
    assert result["status"] == "BLOCK"
    assert not (out_dir / DIRECTOR_IR_FILENAME).exists()
    blocked_path = out_dir / DIRECTOR_IR_BLOCKED_FILENAME
    assert blocked_path.is_file()
    snap = json.loads(blocked_path.read_text(encoding="utf-8"))
    assert snap["plan_sha256"] == plan_digest(plan)
    assert snap["ir_sha256"] == result["ir_sha256"]
    assert snap["last_rejection"] == "model_abstained"
    assert any(r["kind"] == "compiled_source" for r in snap["repair_records"])
    telemetry_kinds = [r["kind"] for r in snap["audit_telemetry"]]
    assert "audit_repair_attempt" in telemetry_kinds
    assert "abstained_patch" in telemetry_kinds
    compile_chapter(snap["ir"], snap["plan"])


def test_v2_r1_on_screen_speech_rejects_unknown_cross_space_view_and_allows_off_screen_and_additional_views():
    ir_base, plan = _director2()
    # Place speaker 'staff' in a separate space 'lamp_room' while shot 0 frames 'hall'
    other_space_ir = deepcopy(ir_base)
    other_space_ir["spaces"].append({"id": "lamp_room", "kind": "area", "regions": [{"id": "corner"}]})
    other_space_ir["initial"]["actors"]["staff"] = {"space_id": "lamp_room", "region_id": "corner"}
    other_space_ir["shots"][0]["speech"][0]["speaker_visibility"] = "on_screen"
    other_space_ir["shots"][0]["speech"][0]["mouth_visibility"] = "visible"
    with pytest.raises(SpatialIrError) as exc_info:
        compile_chapter(other_space_ir, plan)
    assert exc_info.value.code == "SPEAKER_VISIBILITY_CONFLICT"
    assert "unknown" in str(exc_info.value)

    # Positive case 1: off_screen speech with unknown cross-space view is allowed
    off_screen_ir = deepcopy(other_space_ir)
    off_screen_ir["shots"][0]["speech"][0]["speaker_visibility"] = "off_screen"
    off_screen_ir["shots"][0]["speech"][0]["mouth_visibility"] = "out_of_frame"
    off_screen_ir["shots"][0]["speech"][0]["sync_requirement"] = "none"
    compile_chapter(off_screen_ir, plan)

    # Positive case 2: explicit cross-space additional_views + visible_actor_ids makes view == 'on_screen'
    cross_view_ir = deepcopy(other_space_ir)
    for ep in ("first", "last"):
        cross_view_ir["shots"][0]["frames"][ep]["framing"]["additional_views"] = [
            {"space_id": "lamp_room", "coverage": "full"}
        ]
        cross_view_ir["shots"][0]["frames"][ep]["framing"]["visible_actor_ids"] = ["staff"]
    compile_chapter(cross_view_ir, plan)


def test_v2_r0_director_repair_records_accepted_patch_telemetry_without_breaking_record_contract():
    ir_base, plan = _director2()
    events = []
    repair = DirectorRepair(
        ir_base,
        plan,
        request_compile_patch=lambda pkt: {"abstain": True},
        request_audit_patch=lambda pkt: {
            "operations": [{"path": "shots[0].frames.first.visual_note", "value": "值班员甲在柜台前查看封条。"}]
        },
        record=lambda kind, payload: events.append((kind, payload)),
    )
    cand = repair.compile_initial()
    repaired = repair.repair_audit_candidate(
        cand,
        [
            {
                "code": "model_audit_VISUAL_CLARITY",
                "shot_id": 1,
                "repairable": True,
                "repair_targets": [{"shot_id": 1, "field_path": "ff_desc"}],
            }
        ],
        round_no=1,
    )
    assert repaired is not None
    # Existing record callback contract preserves only compiled_source events on success
    assert [k for k, _ in events] == ["compiled_source", "compiled_source"]
    telemetry_kinds = [r["kind"] for r in repair.audit_telemetry]
    assert telemetry_kinds == ["audit_repair_attempt", "accepted_patch"]
