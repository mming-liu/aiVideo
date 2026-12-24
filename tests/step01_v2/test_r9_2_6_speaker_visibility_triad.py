"""Offline regression tests for Step01 V2 R9.2.6 (coupled speaker visibility triad)."""
from __future__ import annotations

from copy import deepcopy

import pytest

from step01_v2 import authoring as auth_mod
from step01_v2.compiler import SpatialIrError


def _make_speech_shot(*, speaker_visibility="on_screen", mouth_visibility="visible", sync_requirement="precise") -> dict:
    return {
        "duration_ms": 4000,
        "segments": [{"end_ms": 4000, "motion": "standing"}],
        "frames": {
            "first": {"framing": {"space_id": "room", "coverage": "full"}, "visual_note": "s", "events": []},
            "last": {"framing": {"space_id": "room", "coverage": "full"}, "visual_note": "e", "events": []},
        },
        "speech": [
            {
                "voice_ref": "D1",
                "text_span": [0, 4],
                "start_ms": 0,
                "end_ms": 3000,
                "speaker_visibility": speaker_visibility,
                "mouth_visibility": mouth_visibility,
                "sync_requirement": sync_requirement,
            }
        ],
    }


def test_r9_2_6_off_screen_triad_sync_allowed_in_one_patch():
    """Flipping speaker_visibility to off_screen with mouth_visibility=out_of_frame & sync_requirement=none succeeds."""
    orig = _make_speech_shot()
    cand = deepcopy(orig)
    cand["speech"][0]["speaker_visibility"] = "off_screen"
    cand["speech"][0]["mouth_visibility"] = "out_of_frame"
    cand["speech"][0]["sync_requirement"] = "none"
    exc = SpatialIrError(
        "SPEAKER_VISIBILITY_CONFLICT",
        "shots[0].speech[0].speaker_visibility",
        "speaker is off-screen",
    )
    validated = auth_mod._validate_single_shot_patch(orig, {"shot_index": 0, "shot": cand}, 0, exc)
    assert validated["speech"][0]["speaker_visibility"] == "off_screen"
    assert validated["speech"][0]["mouth_visibility"] == "out_of_frame"
    assert validated["speech"][0]["sync_requirement"] == "none"


def test_r9_2_6_rejects_unknown_speaker_and_on_screen_sync_weakening():
    """speaker_visibility='unknown' and weakening sync_requirement while on_screen are still hard-rejected."""
    orig = _make_speech_shot()
    exc = SpatialIrError(
        "SPEAKER_VISIBILITY_CONFLICT",
        "shots[0].speech[0].speaker_visibility",
        "speaker conflict",
    )

    cand_unknown = deepcopy(orig)
    cand_unknown["speech"][0]["speaker_visibility"] = "unknown"
    with pytest.raises(SpatialIrError) as err_u:
        auth_mod._validate_single_shot_patch(orig, {"shot_index": 0, "shot": cand_unknown}, 0, exc)
    assert err_u.value.code == "LOCAL_REPAIR_REJECTED"

    cand_weaken = deepcopy(orig)
    cand_weaken["speech"][0]["sync_requirement"] = "none"
    with pytest.raises(SpatialIrError) as err_w:
        auth_mod._validate_single_shot_patch(orig, {"shot_index": 0, "shot": cand_weaken}, 0, exc)
    assert err_w.value.code == "LOCAL_REPAIR_REJECTED"


def test_r9_2_6_shot_compile_repair_prompt_documents_triad():
    assert "off_screen" in auth_mod.SHOT_COMPILE_REPAIR_PROMPT
    assert "out_of_frame" in auth_mod.SHOT_COMPILE_REPAIR_PROMPT
    assert "sync_requirement" in auth_mod.SHOT_COMPILE_REPAIR_PROMPT
