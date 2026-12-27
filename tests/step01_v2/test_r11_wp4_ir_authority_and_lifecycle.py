"""R11 WP4: director IR authority map, lifecycle gate wiring & projection integrity tests."""
from __future__ import annotations

from shared.plan_cache import plan_digest
from step01_v2.handoff import build_chapter_context_snapshot
from step01_v2.production import (
    DIRECTOR_AUTHORITY_MAP,
    check_compiled_preaudit_readiness,
    verify_director_projection_integrity,
)


def test_authority_map_covers_single_owners():
    assert DIRECTOR_AUTHORITY_MAP["novel_and_facts"] == "verified_plan"
    assert DIRECTOR_AUTHORITY_MAP["voice_text_and_speaker"] == "frozen_voice_plan"
    assert DIRECTOR_AUTHORITY_MAP["frame_layouts_and_derived_states"] == "compiler"
    assert DIRECTOR_AUTHORITY_MAP["final_script"] == "compiled_output"


def test_preaudit_gate_enforces_lifecycle_deceased_check():
    ctx = build_chapter_context_snapshot(
        identity={"book_name": "卷一", "book_index": 1, "chapter_index": 3},
        novel_text="正文",
        prior_handoff={"source_binding": {"script_revision": "r2"}, "characters": {"乙": {"alive": True}}},
        prior_history=[{"source_binding": {"script_revision": "r1"}, "characters": {"甲": {"alive": False}}}],
    )
    bad_ir = {
        "actors": [{"id": "a1", "name": "甲"}],
        "shots": [{"index": 1, "timeline": "present", "actors": [{"id": "a1", "state": "alive"}], "frames": {}}],
    }
    script = {"shots": [{"index": 1, "duration_sec": 5.0, "motion_desc": "甲走过"}]}
    findings = check_compiled_preaudit_readiness(script, bad_ir, chapter_context=ctx)
    assert any(f["code"] == "LIFECYCLE_DECEASED_RESURRECTED" and f["severity"] == "hard" for f in findings)

    ok_ir = {
        "actors": [{"id": "a1", "name": "甲"}],
        "shots": [
            {"index": 1, "timeline": "flashback", "actors": [{"id": "a1", "state": "alive"}], "frames": {}},
            {"index": 2, "timeline": "present", "actors": [{"id": "a1", "state": "corpse"}], "frames": {}},
            {"index": 3, "timeline": "present", "actors": [{"id": "a1", "mentioned_only": True}], "frames": {}},
        ],
    }
    ok_script = {
        "shots": [
            {"index": 1, "duration_sec": 5.0, "motion_desc": "回忆"},
            {"index": 2, "duration_sec": 5.0, "motion_desc": "尸身"},
            {"index": 3, "duration_sec": 5.0, "motion_desc": "提及"},
        ]
    }
    ok_findings = check_compiled_preaudit_readiness(ok_script, ok_ir, chapter_context=ctx)
    assert not any(f["code"] == "LIFECYCLE_DECEASED_RESURRECTED" for f in ok_findings)


def test_verify_director_projection_integrity_detects_tampering():
    plan = {"shot_beats": ["B1"]}
    ir = {
        "plan_sha256": plan_digest(plan),
        "shots": [{"duration_ms": 5000, "speech": [{"voice_ref": "D1"}]}],
    }
    good_script = {
        "shots": [{"duration_sec": 5.0, "speech": {"windows": [{"voice_ref": "D1"}]}}],
    }
    assert verify_director_projection_integrity(good_script, ir, plan) == []

    bad_script = {
        "shots": [{"duration_sec": 8.0, "speech": {"windows": [{"voice_ref": "D2"}]}}],
    }
    issues = verify_director_projection_integrity(bad_script, ir, plan)
    assert len(issues) == 2
    assert all(i["code"] == "DIRECTOR_PROJECTION_DRIFT" for i in issues)


def test_preaudit_readiness_wires_projection_drift_as_hard():
    from step01_v2.production import check_compiled_preaudit_readiness

    plan = {"shot_beats": ["B1"]}
    ir = {
        "plan_sha256": plan_digest(plan),
        "shots": [{"duration_ms": 5000, "speech": [{"voice_ref": "D1"}], "frames": {}}],
    }
    bad_script = {
        "shots": [{"index": 1, "duration_sec": 8.0, "motion_desc": "动作", "speech": {"windows": [{"voice_ref": "D2"}]}}],
    }
    findings = check_compiled_preaudit_readiness(bad_script, ir, plan=plan)
    drift = [f for f in findings if f.get("code") == "DIRECTOR_PROJECTION_DRIFT"]
    assert len(drift) >= 1
    assert all(f.get("severity") == "hard" for f in drift)


def test_passive_transport_requires_bound_death_and_named_visible_evidence():
    from copy import deepcopy

    import pytest

    from step01_v2.chapter import compile_chapter
    from step01_v2.compiler import SpatialIrError, replayed_events
    from step01_v2.production import _missing_retry_events
    from tests.step01_v2.test_chapter import _director2

    ir, plan = _director2()
    opener = deepcopy(ir["shots"][0])
    opener.pop("speech")
    ir["shots"].insert(0, opener)
    frames = ir["shots"][1]["frames"]
    event = {"op": "move", "actor_id": "guest", "to": {"space_id": "hall", "region_id": "counter"},
             "basis": "镜间由人移至柜台旁。", "state": "corpse"}
    frames["first"]["events"] = [event]
    frames["first"]["visual_note"] = "访客乙已经死去，静卧在柜台旁。"
    ctx = {"lifecycle": {"deceased_characters": ["旧名"]}, "alias_to_canonical": {"访客乙": "旧名"}}

    def issues(candidate, context):
        script = compile_chapter(candidate, plan)
        return [r["code"] for r in check_compiled_preaudit_readiness(
            script, candidate, chapter_context=context, plan=plan,
        ) if r["severity"] == "hard" and r["code"].startswith("LIFECYCLE_")]

    assert not issues(ir, ctx)
    assert "LIFECYCLE_INVALID_CORPSE_MOVE" in issues(ir, None)
    assert "LIFECYCLE_INVALID_CORPSE_MOVE" in issues(ir, {"lifecycle": {"deceased_characters": ["路人"]}})
    for note in ("访客乙静卧。", "访客乙身旁的值班员甲已经死去。", "访客乙已经死去。访客乙抬手。"):
        bad = deepcopy(ir)
        bad["shots"][1]["frames"]["first"]["visual_note"] = note
        assert "LIFECYCLE_INVALID_CORPSE_MOVE" in issues(bad, ctx)
    active = deepcopy(ir)
    active["shots"][1]["frames"]["first"]["events"][0].pop("state")
    assert "LIFECYCLE_DECEASED_RESURRECTED" in issues(active, ctx)
    assert _missing_retry_events(replayed_events(ir), replayed_events(active))
    for field, value in (("state", "unknown"), ("op", "enter")):
        bad = deepcopy(ir)
        bad["shots"][1]["frames"]["first"]["events"][0][field] = value
        with pytest.raises(SpatialIrError) as caught:
            compile_chapter(bad, plan)
        assert caught.value.code == "INVALID_IR"
    frames["last"]["events"] = frames["first"].pop("events")
    frames["first"]["events"] = []
    with pytest.raises(SpatialIrError) as caught:
        compile_chapter(ir, plan)
    assert caught.value.code == "INVALID_IR"


def test_deceased_speaker_blocked_on_present_even_without_move():
    from step01_v2.chapter import compile_chapter
    from tests.step01_v2.test_chapter import _director2

    ir, plan = _director2()
    ctx = {"lifecycle": {"deceased_characters": ["值班员甲"]}}
    script = compile_chapter(ir, plan)
    for explicit in (plan, None):
        findings = check_compiled_preaudit_readiness(script, ir, plan=explicit, chapter_context=ctx)
        assert any(r["code"] == "LIFECYCLE_DECEASED_RESURRECTED" and r["severity"] == "hard" for r in findings)
