"""Offline regression tests for Step01 V2 R9.2.5 (_trim_excess_chapter_duration)."""
from __future__ import annotations

from copy import deepcopy

from step01_v2 import production as prod_mod


def _make_24_shot_ir(*, speech_end_ms: int = 3000, silent_dur_ms: int = 10000, spoken_dur_ms: int = 10500) -> dict:
    shots = []
    for i in range(24):
        is_spoken = i < 16
        dur = spoken_dur_ms if is_spoken else silent_dur_ms
        sh = {
            "duration_ms": dur,
            "segments": [
                {"end_ms": dur // 2, "motion": f"shot-{i}-a"},
                {"end_ms": dur, "motion": f"shot-{i}-b"},
            ],
            "frames": {
                "first": {"framing": {"space_id": "hall", "coverage": "full"}, "visual_note": "s", "events": []},
                "last": {"framing": {"space_id": "hall", "coverage": "full"}, "visual_note": "e", "events": []},
            },
        }
        if is_spoken:
            sh["speech"] = [{
                "voice_ref": f"D{i + 1}",
                "text_span": [0, 4],
                "start_ms": 0,
                "end_ms": speech_end_ms,
                "speaker_visibility": "on_screen",
                "mouth_visibility": "visible",
                "sync_requirement": "precise",
            }]
        shots.append(sh)
    return {"shots": shots}


def test_r9_2_5_trims_248s_chapter_to_170s_preserving_speech_and_segments():
    """24-shot 248s IR with dead-air tails trims cleanly to <= 170s without touching speech/events."""
    ir = _make_24_shot_ir(speech_end_ms=3000, spoken_dur_ms=10500, silent_dur_ms=10000)
    assert sum(s["duration_ms"] for s in ir["shots"]) == 248_000

    trimmed = prod_mod._trim_excess_chapter_duration(ir, max_duration_sec=170.0)
    new_total = sum(s["duration_ms"] for s in trimmed["shots"])
    assert new_total <= 170_000

    for orig, cur in zip(ir["shots"], trimmed["shots"]):
        assert cur.get("speech") == orig.get("speech")
        assert cur["frames"] == orig["frames"]
        segs = cur["segments"]
        assert segs[0]["end_ms"] > 0
        assert all(segs[k]["end_ms"] > segs[k - 1]["end_ms"] for k in range(1, len(segs)))
        assert segs[-1]["end_ms"] == cur["duration_ms"]
        if cur.get("speech"):
            assert cur["duration_ms"] >= cur["speech"][0]["end_ms"] + 300


def test_r9_2_5_speech_floor_over_170s_is_never_compressed():
    """When physical speech floor itself exceeds 170s, speech windows stay intact and total stays > 170s."""
    ir = _make_24_shot_ir(speech_end_ms=8000, spoken_dur_ms=8300, silent_dur_ms=6000)
    # 16 * 8300 + 8 * 6000 = 132800 + 48000 = 180800 > 170000
    # Floor: 16 * 8300 + 8 * 2500 = 152800 (trimming silent shots brings it under 170s).
    # Make all 24 shots spoken with 8s speech (floor = 24 * 8300 = 199200 > 170000).
    for sh in ir["shots"]:
        sh["duration_ms"] = 8300
        sh["segments"] = [{"end_ms": 8300, "motion": "m"}]
        sh["speech"] = [{
            "voice_ref": "D1",
            "text_span": [0, 4],
            "start_ms": 0,
            "end_ms": 8000,
            "speaker_visibility": "on_screen",
            "mouth_visibility": "visible",
            "sync_requirement": "precise",
        }]
    orig = deepcopy(ir)
    trimmed = prod_mod._trim_excess_chapter_duration(ir, max_duration_sec=170.0)
    assert sum(s["duration_ms"] for s in trimmed["shots"]) == 24 * 8300
    assert trimmed == orig


def test_r9_2_5_under_ceiling_is_untouched():
    """IR already <= 170s is returned unchanged."""
    ir = _make_24_shot_ir(speech_end_ms=2000, spoken_dur_ms=5000, silent_dur_ms=5000)
    assert sum(s["duration_ms"] for s in ir["shots"]) == 120_000
    trimmed = prod_mod._trim_excess_chapter_duration(ir, max_duration_sec=170.0)
    assert trimmed is ir
