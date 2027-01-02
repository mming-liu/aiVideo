# -*- coding: utf-8 -*-
"""WP5 offline verification: Type A/B derived candidates, single-segment recovery & zero-network E2E."""
from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from pathlib import Path

import pytest

from shared.derived_candidate_contract import (
    DerivedCandidateError,
    KIND_CONTENT_REVISION,
    KIND_MEDIA_EXECUTION,
    build_content_or_physical_revision,
    build_media_execution_derivation,
    can_reuse_media_derivation,
    recover_single_segment_in_candidate,
    reject_candidate,
    validate_offline_candidate_record,
    write_candidate_artifact,
)
from shared.video_media_plan import build_script_clip_adaptation_plan, derive_script_visual_segments


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_type_a_media_derivation_reuses_when_unchanged_and_invalidates_on_any_dep_change(tmp_path: Path):
    formal_dir = tmp_path / "formal_output"
    formal_dir.mkdir()
    formal_commit = formal_dir / "step01_commit.json"
    formal_commit.write_text(json.dumps({"script_revision": "rev-1", "status": "COMMITTED"}), encoding="utf-8")
    before_sha = _sha256(formal_commit)

    script = {
        "script_revision": "rev-1",
        "shots": [
            {"index": 1, "duration_sec": 5.0, "ff_desc": "起", "lf_desc": "终",
             "motion_segments": [{"start": 0.0, "end": 5.0, "text": "动"}]},
        ],
    }
    vsegs = derive_script_visual_segments(script, parent_script_revision="rev-1")
    clips = build_script_clip_adaptation_plan(
        script, provider="volcengine", model_id="doubao-seedance-2-0", duration_range=(4, 15)
    )
    cand = build_media_execution_derivation(
        parent_script_revision="rev-1",
        parent_ir_sha256="ir-aaa",
        parent_plan_sha256="plan-aaa",
        parent_commit_digest="cm-aaa",
        parent_audit_digest="au-aaa",
        visual_segments=vsegs,
        clip_plan=clips,
        model_id="doubao-seedance-2-0",
        media_policy="first_last",
        frame_digests={"shot-1:ff": "fsha1", "shot-1:lf": "fsha2"},
    )
    assert cand["candidate_kind"] == KIND_MEDIA_EXECUTION
    assert cand["replaces_parent_script_revision"] is False
    assert cand["formal_consumed"] == 0

    # Writing to isolated candidate root succeeds; writing directly to formal_dir fails closed
    cand_root = tmp_path / "isolated_candidates" / "exp1"
    out = write_candidate_artifact(cand, cand_root, formal_root=formal_dir)
    assert out.is_file()
    with pytest.raises(DerivedCandidateError) as exc_formal:
        write_candidate_artifact(cand, formal_dir, formal_root=formal_dir)
    assert exc_formal.value.code == "formal_root_write_forbidden"

    # Exact reuse succeeds when all dependencies match
    ok, reasons = can_reuse_media_derivation(
        cand,
        parent_script_revision="rev-1",
        parent_ir_sha256="ir-aaa",
        parent_plan_sha256="plan-aaa",
        model_id="doubao-seedance-2-0",
        media_policy="first_last",
        frame_digests={"shot-1:ff": "fsha1", "shot-1:lf": "fsha2"},
    )
    assert ok is True and reasons == []

    # Any dependency drift invalidates reuse
    for kw, expected_reason in (
        ({"parent_script_revision": "rev-2"}, "parent_script_revision_changed"),
        ({"parent_ir_sha256": "ir-bbb"}, "parent_ir_sha256_changed"),
        ({"model_id": "doubao-seedance-1-5-pro"}, "model_id_changed"),
        ({"media_policy": "reference"}, "media_policy_changed"),
        ({"frame_digests": {"shot-1:ff": "fsha_new", "shot-1:lf": "fsha2"}}, "frame_digests_changed"),
    ):
        base = {
            "parent_script_revision": "rev-1",
            "parent_ir_sha256": "ir-aaa",
            "parent_plan_sha256": "plan-aaa",
            "model_id": "doubao-seedance-2-0",
            "media_policy": "first_last",
            "frame_digests": {"shot-1:ff": "fsha1", "shot-1:lf": "fsha2"},
        }
        base.update(kw)
        hit, why = can_reuse_media_derivation(cand, **base)
        assert hit is False and expected_reason in why

    # Formal commit file byte-identical before & after
    assert _sha256(formal_commit) == before_sha


def test_single_segment_local_recovery_never_mutates_sibling_segments_or_formal_files(tmp_path: Path):
    formal_asset = tmp_path / "formal" / "prop.png"
    formal_asset.parent.mkdir(parents=True)
    formal_asset.write_bytes(b"formal-asset-bytes")
    formal_sha = _sha256(formal_asset)

    cand_root = tmp_path / "candidates" / "run1"
    r0 = recover_single_segment_in_candidate(cand_root, segment_id="vseg-13-0", replacement_payload={"v": 1}, formal_root=formal_asset.parent)
    r1 = recover_single_segment_in_candidate(cand_root, segment_id="vseg-13-1", replacement_payload={"v": 1}, formal_root=formal_asset.parent)
    r0_sha_before = _sha256(Path(r0["path"]))

    # Recover ONLY segment 1 -> segment 0 and formal asset remain byte-identical
    r1_new = recover_single_segment_in_candidate(cand_root, segment_id="vseg-13-1", replacement_payload={"v": 2, "retried": True}, formal_root=formal_asset.parent)
    assert r1_new["digest"] != r1["digest"]
    assert _sha256(Path(r0["path"])) == r0_sha_before
    assert _sha256(formal_asset) == formal_sha


def test_type_b_content_revision_preserves_historical_audit_forbids_committed_and_supports_rejection(tmp_path: Path):
    parent_commit = {"run_id": "run-001", "script_revision": "rev-1", "status": "COMMITTED"}
    parent_audit = {"status": "ok", "issues": [{"code": "model_audit_FF_RESULT_LEAK", "shot_id": "6"}]}
    parent_ir = {"shots": [{"frames": {"first": {"visual_note": "人物甲正把长笛从唇边放下"}}}]}
    cand_ir = deepcopy(parent_ir)
    cand_ir["shots"][0]["frames"]["first"]["visual_note"] = "人物甲长笛尚在唇边，笛声方歇"

    rev = build_content_or_physical_revision(
        parent_commit=parent_commit,
        parent_audit=parent_audit,
        parent_ir=parent_ir,
        candidate_ir=cand_ir,
        change_reason="fix #6 FF_RESULT_LEAK note-only",
        recompile_result={"status": "compiled_offline"},
        preserved_invariants={"voice_unchanged": True, "facts_unchanged": True, "handoff_unchanged": True},
    )
    assert rev["candidate_kind"] == KIND_CONTENT_REVISION
    assert rev["requires_independent_audit"] is True
    assert rev["old_audit_reused_as_current"] is False
    assert rev["acceptance_status"] == "pending_independent_review"
    assert rev["historical_evidence"]["parent_audit_summary"]["valid_for_candidate"] is False
    assert len(rev["field_diffs"]) == 1
    assert rev["field_diffs"][0]["path"] == "shots[0].frames.first.visual_note"

    # Attempting to mark an offline candidate COMMITTED MUST fail closed
    forged = deepcopy(rev)
    forged["acceptance_status"] = "COMMITTED"
    with pytest.raises(DerivedCandidateError) as exc_c:
        validate_offline_candidate_record(forged)
    assert exc_c.value.code == "offline_committed_forbidden"

    # Attempting to reuse old audit as current pass MUST fail closed
    forged_audit = deepcopy(rev)
    forged_audit["old_audit_reused_as_current"] = True
    with pytest.raises(DerivedCandidateError) as exc_a:
        validate_offline_candidate_record(forged_audit)
    assert exc_a.value.code == "stale_audit_reuse_forbidden"

    # Rejection leaves parent untouched and marks candidate rejected
    rejected = reject_candidate(rev, reason="independent_review_requested_changes")
    assert rejected["rejected"] is True
    assert rejected["acceptance_status"] == "rejected"
    assert parent_ir["shots"][0]["frames"]["first"]["visual_note"] == "人物甲正把长笛从唇边放下"


def test_zero_network_assertion_on_real_production_entries(tmp_path: Path, monkeypatch):
    """Assert 0 outbound HTTP/socket calls across Step02a build_visual_plan and Step02b build_plan."""
    import urllib.request
    network_calls: list = []

    def _forbid(*args, **kwargs):
        network_calls.append((args, kwargs))
        raise AssertionError("network call forbidden in offline verification")

    monkeypatch.setattr(urllib.request, "urlopen", _forbid)
    try:
        import httpx
        monkeypatch.setattr(httpx, "post", _forbid)
        monkeypatch.setattr(httpx, "get", _forbid)
    except Exception:
        pass

    from step02a_frame_gen.execution_plan import build_visual_plan
    from step02b_video_gen import main as step02b_main

    monkeypatch.setenv("VIDEO_REFERENCE_MODE", "text")
    monkeypatch.setenv("VIDEO_MEDIA_POLICY", "auto")
    script = {
        "chapter_index": 1,
        "book_index": 1,
        "book_name": "synthetic",
        "script_revision": "rev-zero-net",
        "characters": [{"identifier": "甲", "name": "甲"}],
        "shots": [
            {
                "index": 1,
                "duration_sec": 5.0,
                "location": "庭院",
                "main_subject": "甲",
                "ff_desc": "甲站在庭院。",
                "lf_desc": "甲转身离开。",
                "motion_desc": "0-5秒：甲转身离开。",
                "frame_assets": {"ff": [], "lf": [], "kfs": []},
                "frame_layouts": {
                    "ff": [{"name": "甲", "presence": "present", "on_screen": True, "props": []}],
                    "lf": [{"name": "甲", "presence": "present", "on_screen": True, "props": []}],
                    "kfs": [],
                },
            }
        ],
    }
    scope = {"chapter": 1, "book_index": 1, "book_name": "synthetic"}
    vplan = build_visual_plan(script, scope=scope, props_bank={}, scenes_bank={})
    assert vplan["status"] == "planned"

    plan2b = step02b_main.build_plan(
        script,
        tmp_path / "shots",
        only_indices={1},
        chapter=1,
        provider="volcengine",
        model_id="doubao-seedance-2-0",
        visual_plan=vplan,
        scope=scope,
    )
    assert len(plan2b["shots"]) == 1
    assert network_calls == []
