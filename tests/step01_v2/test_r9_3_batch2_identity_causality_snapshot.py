"""Offline regression tests for R9.3 Batch 2 (R9.3-F, R9.3-G, R9.3-C)."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from shared.quality_gate import compute_script_revision
from step01_script_gen.cross_field_checks import _result_action_issues
from step01_script_gen.orchestrator import persist as persist_mod
from step01_script_gen.quality_issues import _character_roster_and_subject_issues
from step01_v2 import authoring as auth_mod
from step01_v2 import compiler as compiler_mod


# ---------------------------------------------------------------------------
# R9.3-F: main_subject / actor identity decoupling & timeline boundary
# ---------------------------------------------------------------------------

def test_r9_3_f_action_phrase_main_subject_never_becomes_entity_id():
    """Action phrases in main_subject must resolve to registered actors, never raw phrases."""
    script = {
        "characters": [{"name": "刺客"}, {"name": "杨旭"}],
        "shots": [
            {
                "index": 11,
                "main_subject": "刺客跃上船头",
                "frame_layouts": {"ff": [{"name": "杨旭"}], "lf": [{"name": "杨旭"}]},
            },
            {
                "index": 12,
                "main_subject": "刺客刺杀杨旭",
                "frame_layouts": {"ff": [{"name": "刺客"}], "lf": [{"name": "刺客"}]},
            },
        ],
    }
    issues = _character_roster_and_subject_issues(script)
    missing = [it for it in issues if it.code == "frame_layout_subject_missing"]
    entity_ids = {(it.shot_id, it.entity_id) for it in missing}
    assert (11, "刺客") in entity_ids
    assert (12, "杨旭") in entity_ids
    assert not any("跃上船头" in str(it.entity_id) for it in missing)
    assert not any("刺杀杨旭" in str(it.entity_id) for it in missing)


def test_r9_3_f_cross_genre_phrase_resolves_registered_actor_only():
    script = {
        "characters": [{"name": "Pilot"}, {"name": "Warden"}],
        "shots": [
            {
                "index": 3,
                "main_subject": "Pilot opens airlock",
                "frame_layouts": {"ff": [{"name": "Warden"}], "lf": [{"name": "Warden"}]},
            },
        ],
    }
    issues = _character_roster_and_subject_issues(script)
    missing = [it for it in issues if it.code == "frame_layout_subject_missing"]
    assert [(it.shot_id, it.entity_id) for it in missing] == [(3, "Pilot")]


def test_r9_3_f_timeline_boundary_forbids_events_auth():
    shot = {
        "duration_ms": 5000,
        "timeline": "present",
        "segments": [{"end_ms": 5000, "motion": "talk"}],
        "speech": [{
            "voice_ref": "V1",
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
    exc = compiler_mod.SpatialIrError(
        "SPEAKER_VISIBILITY_CONFLICT",
        "shots[4].speech[0].speaker_visibility",
        "conflict on boundary",
        entity_id="actor_a",
    )
    auth = auth_mod._single_shot_authorization(
        shot, 4, exc,
        state_before={"actors": {"actor_a": {"space_id": "boat", "region_id": "bow"}}},
        prev_shot={"timeline": "fb_past"},
    )
    assert auth["is_timeline_boundary"] is True
    assert auth["allowed_event_ops"] == []
    assert "events" not in auth["allowed_fields"]


# ---------------------------------------------------------------------------
# R9.3-G: All 6 required _result_action_issues causality cases
# ---------------------------------------------------------------------------

def _make_action_shot(lf_desc: str, motion_desc: str, cast: tuple[str, str] = ("张十三", "听香")) -> dict:
    return {
        "ff_desc": f"{cast[0]}与{cast[1]}相对而立。",
        "lf_desc": lf_desc,
        "motion_desc": motion_desc,
        "frame_layouts": {
            "ff": [{"name": cast[0]}, {"name": cast[1]}],
            "lf": [{"name": cast[0]}, {"name": cast[1]}],
        },
    }


def test_r9_3_g_case1_run4_shot19_valid_split_clause_passes():
    shot = _make_action_shot(
        "张十三怒极，反手一记耳光把听香打呆",
        "2.5–5秒，张十三反手一记耳光，听香呆住",
    )
    assert _result_action_issues(shot, 19) == []


def test_r9_3_g_case2_role_reversal_rejected():
    shot = _make_action_shot(
        "张十三怒极，反手一记耳光把听香打呆",
        "2.5–5秒，听香反手一记耳光，张十三呆住",
    )
    issues = _result_action_issues(shot, 19)
    assert [it.code for it in issues] == ["result_action_support"]


def test_r9_3_g_case3_negation_rejected():
    shot = _make_action_shot(
        "张十三怒极，反手一记耳光把听香打呆",
        "2.5–5秒，张十三没有打耳光，听香后退",
    )
    issues = _result_action_issues(shot, 19)
    assert [it.code for it in issues] == ["result_action_support"]


def test_r9_3_g_case4_mental_or_recall_rejected():
    for motion in (
        "2.5–5秒，张十三想到一记耳光，听香愣住",
        "2.5–5秒，张十三回忆起反手一记耳光，听香沉默",
    ):
        shot = _make_action_shot("张十三怒极，反手一记耳光把听香打呆", motion)
        issues = _result_action_issues(shot, 19)
        assert [it.code for it in issues] == ["result_action_support"]


def test_r9_3_g_case5_missing_process_blocked():
    shot = _make_action_shot(
        "张十三怒极，反手一记耳光把听香打呆",
        "2.5–5秒，两人沉默对峙",
    )
    issues = _result_action_issues(shot, 19)
    assert [it.code for it in issues] == ["result_action_support"]


def test_r9_3_g_case6_cross_genre_order_pass_and_swap_reject():
    ok_shot = _make_action_shot(
        "林校尉上前，挥拳击中周捕头",
        "0–3秒，林校尉跨步挥拳，周捕头踉跄后退",
        cast=("林校尉", "周捕头"),
    )
    assert _result_action_issues(ok_shot, 7) == []

    bad_shot = _make_action_shot(
        "林校尉上前，挥拳击中周捕头",
        "0–3秒，周捕头跨步挥拳，林校尉踉跄后退",
        cast=("林校尉", "周捕头"),
    )
    assert [it.code for it in _result_action_issues(bad_shot, 7)] == ["result_action_support"]


# ---------------------------------------------------------------------------
# R9.3-C: Immutable isolated plan snapshot in _snapshot_run_artifacts
# ---------------------------------------------------------------------------

def test_r9_3_c_snapshot_writes_isolated_plan_without_overwriting_formal_cache(tmp_path: Path, monkeypatch):
    chap_dir = tmp_path / "chapter_001"
    chap_dir.mkdir()
    formal_cache = chap_dir / "chapter_outline.cache.json"
    formal_payload = {"schema": "old", "outline_id": "formal-existing"}
    formal_cache.write_text(json.dumps(formal_payload, ensure_ascii=False), encoding="utf-8")
    orig_formal_bytes = formal_cache.read_bytes()

    script = {
        "book_name": "test_book",
        "chapter_index": 1,
        "chapter_outline": {"schema": "outline", "shot_beats": [{"beat": 1}]},
        "shots": [{"index": 1, "duration_sec": 5.0}],
    }
    rev = compute_script_revision(script)
    audit = {"input_revision": rev, "run_id": "run-r93c"}

    fake_mrt = SimpleNamespace(
        OUTPUT_FILE=chap_dir / "script.json",
        NOVEL_CHAPTER=1,
        _step01_run_id=lambda: "run-r93c",
        _logger=SimpleNamespace(info=lambda *a, **kw: None, warn=lambda *a, **kw: None),
    )
    monkeypatch.setattr(persist_mod, "_mrt", fake_mrt)
    # Prevent pytest from writing into repo .tmp or invoking unrelated hooks.
    monkeypatch.setenv("BOOK_NAME", "test_book")
    monkeypatch.setenv("NOVEL_CHAPTER", "1")

    captured: dict = {}
    from step01_script_gen import resume as resume_mod
    orig_build = resume_mod.build_manifest

    def _spy_build(*args, **kwargs):
        captured["plan_path"] = kwargs.get("plan_path")
        return orig_build(*args, **kwargs)

    monkeypatch.setattr(resume_mod, "build_manifest", _spy_build)

    persist_mod._snapshot_run_artifacts(script, audit=audit, novel_text="测试原文。")

    # Formal cache must be byte-for-byte untouched.
    assert formal_cache.read_bytes() == orig_formal_bytes
    # Snapshot must have passed an isolated immutable plan copy inside snapshots/.
    plan_p = captured.get("plan_path")
    assert plan_p is not None
    plan_path = Path(plan_p)
    assert plan_path.exists()
    assert plan_path.resolve() != formal_cache.resolve()
    assert "snapshots" in plan_path.parts
    # Ensure no dangling tmp error and revision matches snapshot.
    loaded = json.loads(plan_path.read_text(encoding="utf-8"))
    assert loaded.get("schema") == "step01.chapter_outline.cache.v2"
    assert loaded.get("script_revision") == rev
    assert loaded.get("plan_sha256")
    assert loaded.get("outline") == script["chapter_outline"] or loaded.get("payload") == script["chapter_outline"]
