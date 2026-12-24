"""R9.3 Batch 1 self-contained offline fixtures and regressions (R9.3-B1, R9.3-D, R9.3-E).

Zero dependency on `.tmp/` or `output/`. Covers Run 4–8 failure modes plus two
synthetic fixtures from unrelated genres, entity IDs, and timeline structures.
"""
from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace

import pytest

from step01_script_gen.quality_issues import MIN_SHOT_DURATION_SEC, _shot_duration_issues
from step01_v2 import authoring as auth_mod
from step01_v2 import chapter as chapter_mod
from step01_v2 import production as prod_mod
from step01_v2.compiler import SpatialIrError


# ---------------------------------------------------------------------------
# Self-contained fixtures (Run 4–8 patterns + 2 cross-genre synthetic cases)
# ---------------------------------------------------------------------------

def _build_run4_style_ir() -> dict:
    """Run 4 pattern: 24 shots totaling 248s, feasible dead-air slack, flashback + prop state."""
    shots = []
    for i in range(24):
        is_spoken = i < 16
        dur_ms = 10_500 if is_spoken else 10_000
        sh: dict = {
            "duration_ms": dur_ms,
            "timeline": "flashback_1" if i in (8, 9) else "main",
            "segments": [
                {"end_ms": dur_ms // 2, "motion": f"m-{i}-a"},
                {"end_ms": dur_ms, "motion": f"m-{i}-b"},
            ],
            "frames": {
                "first": {
                    "framing": {"space_id": "hall", "coverage": "full"},
                    "visual_note": f"start-{i}",
                    "events": [],
                },
                "last": {
                    "framing": {"space_id": "hall", "coverage": "full"},
                    "visual_note": f"end-{i}",
                    "events": (
                        [{
                            "op": "set_prop",
                            "prop_id": "token",
                            "to": {"state": "placed", "location": {"space_id": "hall", "region_id": "table"}},
                            "basis": "placed on table",
                        }]
                        if i == 5
                        else []
                    ),
                },
            },
        }
        if is_spoken:
            sh["speech"] = [{
                "voice_ref": f"V{i + 1}",
                "text_span": [0, 4],
                "start_ms": 0,
                "end_ms": 3000,
                "speaker_visibility": "on_screen",
                "mouth_visibility": "visible",
                "sync_requirement": "precise",
            }]
        shots.append(sh)
    return {"shots": shots}


def _build_run5_style_infeasible_ir() -> dict:
    """Run 5 pattern: 24 shots totaling 248s whose incompressible speech/min floors exceed 170s."""
    shots = []
    for i in range(24):
        dur_ms = 10_500 if i < 16 else 10_000
        sh: dict = {
            "duration_ms": dur_ms,
            "segments": [{"end_ms": dur_ms, "motion": f"s-{i}"}],
            "frames": {
                "first": {"framing": {"space_id": "deck", "coverage": "full"}, "visual_note": "a", "events": []},
                "last": {"framing": {"space_id": "deck", "coverage": "full"}, "visual_note": "b", "events": []},
            },
            "speech": [{
                "voice_ref": f"L{i + 1}",
                "text_span": [0, 12],
                "start_ms": 0,
                "end_ms": 7200,
                "speaker_visibility": "on_screen",
                "mouth_visibility": "visible",
                "sync_requirement": "precise",
            }],
        }
        shots.append(sh)
    return {"shots": shots}


def _build_synthetic_scifi_ir(*, shot_count: int = 12, dur_ms: int = 16_000, speech_end_ms: int = 2500) -> dict:
    """Synthetic fixture 1: orbital station sci-fi chapter with non-default IDs and flashback."""
    shots = []
    for i in range(shot_count):
        shots.append({
            "duration_ms": dur_ms,
            "timeline": "archive_mem" if i == 3 else "main",
            "segments": [{"end_ms": dur_ms, "motion": f"orbit-{i}"}],
            "frames": {
                "first": {"framing": {"space_id": "airlock_9", "coverage": "full"}, "visual_note": "init", "events": []},
                "last": {"framing": {"space_id": "airlock_9", "coverage": "full"}, "visual_note": "fin", "events": []},
            },
            "speech": [{
                "voice_ref": f"COMMS_{i}",
                "text_span": [0, 6],
                "start_ms": 0,
                "end_ms": speech_end_ms,
                "speaker_visibility": "off_screen",
                "mouth_visibility": "out_of_frame",
                "sync_requirement": "none",
            }],
        })
    return {"shots": shots}


def _build_synthetic_courtroom_ir(*, shot_count: int = 18, dur_ms: int = 11_000, speech_end_ms: int = 9600) -> dict:
    """Synthetic fixture 2: courtroom drama chapter whose legal floor exceeds 170s."""
    shots = []
    for i in range(shot_count):
        shots.append({
            "duration_ms": dur_ms,
            "segments": [{"end_ms": dur_ms, "motion": f"bench-{i}"}],
            "frames": {
                "first": {"framing": {"space_id": "tribunal", "coverage": "full"}, "visual_note": "f", "events": []},
                "last": {"framing": {"space_id": "tribunal", "coverage": "full"}, "visual_note": "l", "events": []},
            },
            "speech": [{
                "voice_ref": f"EXH_{i}",
                "text_span": [0, 20],
                "start_ms": 0,
                "end_ms": speech_end_ms,
                "speaker_visibility": "on_screen",
                "mouth_visibility": "visible",
                "sync_requirement": "precise",
            }],
        })
    return {"shots": shots}


# ---------------------------------------------------------------------------
# R9.3-D: Duration trimming unified with MIN_SHOT_DURATION_SEC
# ---------------------------------------------------------------------------

def test_r9_3_d_run4_trims_within_ceiling_and_passes_min_shot_gate():
    ir = _build_run4_style_ir()
    orig = deepcopy(ir)
    assert sum(s["duration_ms"] for s in ir["shots"]) == 248_000

    diag: dict = {}
    trimmed = prod_mod._trim_excess_chapter_duration(ir, max_duration_sec=170.0, diag_out=diag)
    assert diag["status"] == "trimmed"
    assert diag["feasible"] is True
    assert diag["min_non_final_shot_ms"] == int(round(MIN_SHOT_DURATION_SEC * 1000))

    new_total = sum(s["duration_ms"] for s in trimmed["shots"])
    assert new_total <= 170_000

    # Verify against the authoritative quality_issues duration gate.
    script = {
        "shots": [
            {
                "index": i + 1,
                "duration_sec": s["duration_ms"] / 1000.0,
                "dialogue": "",
                "narration": "",
            }
            for i, s in enumerate(trimmed["shots"])
        ]
    }
    issues = _shot_duration_issues(script)
    assert not [it for it in issues if it.code == "shot_duration_below_min"]

    # Protected fields untouched.
    for old_s, new_s in zip(orig["shots"], trimmed["shots"]):
        assert new_s.get("speech") == old_s.get("speech")
        assert new_s["frames"] == old_s["frames"]
        assert new_s.get("timeline") == old_s.get("timeline")

    # Idempotent on second call.
    diag2: dict = {}
    trimmed2 = prod_mod._trim_excess_chapter_duration(trimmed, max_duration_sec=170.0, diag_out=diag2)
    assert trimmed2 is trimmed
    assert diag2["status"] == "ok"
    assert diag2["trimmed_ms"] == 0


def test_r9_3_d_run5_reports_duration_infeasible_without_force_trim():
    ir = _build_run5_style_infeasible_ir()
    orig = deepcopy(ir)
    diag: dict = {}
    # Floor per shot: max(3500, 7200+300) = 7500ms; 24 * 7500 = 180_000ms > 170_000ms.
    trimmed = prod_mod._trim_excess_chapter_duration(ir, max_duration_sec=170.0, diag_out=diag)
    assert trimmed is ir
    assert trimmed == orig
    assert diag["status"] == "duration_infeasible"
    assert diag["code"] == "duration_infeasible"
    assert diag["feasible"] is False
    assert diag["deficit_ms"] == 10_000
    assert diag["min_total_ms"] == 180_000


def test_r9_3_d_synthetic_scifi_and_courtroom_fixtures():
    # Sci-fi: 12 * 16s = 192s, floor 11*3.5 + 2.5 = 41s -> feasible.
    scifi = _build_synthetic_scifi_ir()
    d1: dict = {}
    scifi_trimmed = prod_mod._trim_excess_chapter_duration(scifi, max_duration_sec=170.0, diag_out=d1)
    assert d1["status"] == "trimmed"
    assert d1["feasible"] is True
    assert sum(s["duration_ms"] for s in scifi_trimmed["shots"]) <= 170_000
    for s in scifi_trimmed["shots"][:-1]:
        assert s["duration_ms"] >= int(round(MIN_SHOT_DURATION_SEC * 1000))

    # Courtroom: 18 * 11s = 198s, floor 18 * 9.9s = 178.2s > 170s -> infeasible.
    court = _build_synthetic_courtroom_ir()
    d2: dict = {}
    court_trimmed = prod_mod._trim_excess_chapter_duration(court, max_duration_sec=170.0, diag_out=d2)
    assert court_trimmed is court
    assert d2["status"] == "duration_infeasible"
    assert d2["feasible"] is False
    assert d2["deficit_ms"] == 8_200


# ---------------------------------------------------------------------------
# R9.3-E: Unified _single_shot_authorization & diagnostic/rejection consistency
# ---------------------------------------------------------------------------

def test_r9_3_e_run6_run7_speaker_visibility_auth_and_diagnostic_aligned():
    shot = {
        "duration_ms": 6000,
        "timeline": "archive_mem",
        "segments": [{"end_ms": 6000, "motion": "talk"}],
        "speech": [{
            "voice_ref": "COMMS_1",
            "text_span": [0, 4],
            "start_ms": 0,
            "end_ms": 2000,
            "speaker_visibility": "on_screen",
            "mouth_visibility": "visible",
            "sync_requirement": "precise",
        }],
        "frames": {
            "first": {"framing": {"space_id": "bay", "coverage": "full"}, "visual_note": "a", "events": []},
            "last": {"framing": {"space_id": "bay", "coverage": "full"}, "visual_note": "b", "events": []},
        },
    }
    exc = SpatialIrError(
        "SPEAKER_VISIBILITY_CONFLICT",
        "shots[16].speech[0].speaker_visibility",
        "conflict",
        entity_id="pilot_x",
    )
    auth = auth_mod._single_shot_authorization(
        shot, 16, exc, state_before={"actors": {"pilot_x": {"space_id": "boat", "region_id": "bow"}}},
    )
    assert auth["error_code"] == "SPEAKER_VISIBILITY_CONFLICT"
    assert auth["timeline"] == "archive_mem"
    assert auth["shot_index"] == 16
    assert auth["entity_id"] == "pilot_x"
    assert auth["allowed_event_ops"] == []
    assert "events" not in auth["allowed_fields"]
    assert "framing" in auth["allowed_fields"]
    assert "speech.speaker_visibility" in auth["allowed_fields"]
    assert "frames.*.events" in auth["protected_fields"]
    assert auth["state_before"] == {"actors": {"pilot_x": {"space_id": "boat", "region_id": "bow"}}}

    # Diagnostic from chapter._speaker_visible must read real dataclass attrs and never suggest 'move'.
    frame_a = SimpleNamespace(
        t_ms=0,
        actors={"pilot_x": SimpleNamespace(space_id="boat", region_id="bow")},
        framing=SimpleNamespace(space_id="bay"),
        view_of_actor=lambda _aid: "unknown",
    )
    frame_b = SimpleNamespace(t_ms=6000)
    compiled_shot = SimpleNamespace(frames=[frame_a, frame_b])
    token = {"start_sec": 0.0, "end_sec": 2.0, "speaker_visibility": "on_screen"}
    with pytest.raises(SpatialIrError) as ei:
        chapter_mod._speaker_visible(compiled_shot, token, "pilot_x", "shots[16].speech[0]")
    msg = str(ei.value)
    assert "'boat/bow'" in msg
    assert "space 'bay'" in msg
    assert "'?'" not in msg
    assert "emit a 'move' event" not in msg
    assert "events are not authorized" in msg


def test_r9_3_e_run8_local_repair_rejection_preserves_both_errors():
    """Real _validate_single_shot_patch rejection keeps __cause__ and production preserves both errors."""
    orig_shot = {
        "duration_ms": 6000,
        "segments": [{"end_ms": 6000, "motion": "talk"}],
        "speech": [{
            "voice_ref": "COMMS_1",
            "text_span": [0, 4],
            "start_ms": 0,
            "end_ms": 2000,
            "speaker_visibility": "on_screen",
            "mouth_visibility": "visible",
            "sync_requirement": "precise",
        }],
        "frames": {
            "first": {"framing": {"space_id": "bay", "coverage": "full"}, "visual_note": "a", "events": []},
            "last": {"framing": {"space_id": "bay", "coverage": "full"}, "visual_note": "b", "events": []},
        },
    }
    orig_err = SpatialIrError(
        "SPEAKER_VISIBILITY_CONFLICT",
        "shots[16].speech[0].speaker_visibility",
        "actor view is unknown",
        entity_id="pilot_x",
    )
    bad_cand = deepcopy(orig_shot)
    bad_cand["frames"]["first"]["events"] = [{
        "op": "move",
        "actor_id": "pilot_x",
        "to": {"space_id": "bay", "region_id": "main"},
        "basis": "unauthorized move",
    }]
    with pytest.raises(SpatialIrError) as ei:
        auth_mod._validate_single_shot_patch(
            orig_shot, {"shot_index": 16, "shot": bad_cand}, 16, orig_err,
        )
    rej_err = ei.value
    assert rej_err.code == "LOCAL_REPAIR_REJECTED"
    assert isinstance(rej_err.__cause__, SpatialIrError)
    assert rej_err.__cause__.code == "SPEAKER_VISIBILITY_CONFLICT"
    assert "does not authorize modifying frames.first.events" in str(rej_err)

    # Confirm production.py preserves both original_compile_error and repair_rejection_reason.
    prod_src = (
        __import__("pathlib").Path(prod_mod.__file__).read_text(encoding="utf-8")
    )
    assert "original_compile_error" in prod_src
    assert "repair_rejection_reason" in prod_src
    assert "| LOCAL_REPAIR_REJECTED:" in prod_src
