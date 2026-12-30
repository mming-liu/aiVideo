"""Offline end-to-end integration tests for step01_v2 production layer (V2-P2/P3/P4)."""
from __future__ import annotations

import json
import os
from copy import deepcopy
from unittest.mock import patch

import pytest

from shared.plan_cache import plan_digest
from step01_v2.compiler import SpatialIrError
from step01_v2.production import (
    DIRECTOR_HANDOFF_FILENAME,
    DIRECTOR_IR_FILENAME,
    build_author_user_prompt,
    load_prior_handoff_context,
    prepare_frozen_plan,
    run_v2_chapter_pipeline,
)
from tests.step01_v2.test_chapter import _director2
from tests.step01_v2.test_v1_handoff_adapter import _patch_gates, _seed_v1_chapter


def test_prepare_frozen_plan_and_author_prompt_bind_voice_index():
    _ir, plan = _director2()
    bundle = prepare_frozen_plan("值班员甲问：“封条还在吗？”", plan=plan)
    assert bundle["plan_sha256"] == plan_digest(plan)
    assert len(bundle["voice_index"]) >= 1
    assert all("estimated_full_duration_ms" in row for row in bundle["voice_index"])

    prompt = build_author_user_prompt(
        identity={"book_name": "测试卷", "book_index": 1, "chapter_index": 5},
        novel_text="值班员甲问：“封条还在吗？”",
        plan_bundle=bundle,
        prior_handoff={"schema": "step01.v1-to-v2-handoff/1", "unknown_fields": ["actor_region_coordinates"]},
    )
    assert bundle["plan_sha256"] in prompt
    assert "prior_handoff" in prompt
    assert "actor_region_coordinates" in prompt


def test_prepare_frozen_plan_accepts_lightweight_plan_key_and_surfaces_failure_detail():
    _ir, plan = _director2()
    with patch(
        "step01_script_gen.lightweight_plan.generate_lightweight_outline_result",
        return_value={"executable": True, "plan": plan, "failure": None},
    ):
        bundle = prepare_frozen_plan("值班员甲问：“封条还在吗？”")
        assert bundle["plan_sha256"] == plan_digest(plan)

    with patch(
        "step01_script_gen.lightweight_plan.generate_lightweight_outline_result",
        return_value={
            "executable": False,
            "plan": None,
            "failure": {"code": "outline_invalid", "detail": "单条超限"},
        },
    ), pytest.raises(ValueError, match="outline_invalid: 单条超限"):
        prepare_frozen_plan("值班员甲问：“封条还在吗？”")


def test_run_v2_pipeline_with_v1_prior_handoff_retry_and_ir_persistence(tmp_path):
    prior_dir = tmp_path / "chapter_004"
    out_dir = tmp_path / "chapter_005"
    manifest = _seed_v1_chapter(
        prior_dir,
        book_name="测试卷",
        book_index=1,
        chapter_index=4,
        revision="rev_v1_ch04_xyz",
        characters={
            "值班员甲": {"alive": True, "persistent_states": [], "carried_props": [], "pose": "站立"},
            "访客乙": {"alive": True, "persistent_states": [], "carried_props": [], "pose": "站立"},
            "已故丁": {"alive": False, "persistent_states": [], "carried_props": [], "pose": ""},
        },
        lost_props=[],
        prop_owners=[],
    )

    ir_base, plan = _director2()
    identity = {"book_name": "测试卷", "book_index": 1, "chapter_index": 5}
    ir_base["identity"] = deepcopy(identity)

    attempts = []

    def stub_author(*, identity, novel_text, plan_bundle, prior_handoff=None, retry_feedback=""):
        attempts.append(retry_feedback)
        draft = deepcopy(ir_base)
        if len(attempts) == 1:
            # First attempt intentionally triggers a scale violation on a tiny bed to verify retry loop.
            draft["scene_objects"] = [
                {"id": "bed0", "name": "木床", "category": "furniture", "subtype": "卧榻", "length_m": 0.9, "width_m": 0.4}
            ]
        return draft

    def stub_commit(candidate, novel_text, *, plan, bind_identity, prior_handoff_revision, director_repair, audit_model):
        assert bind_identity is True
        assert prior_handoff_revision == "rev_v1_ch04_xyz"
        director_repair.verify_commit_plan(candidate, plan)
        return candidate, {"status": "COMMITTED", "revision": "rev_v2_ch05_001"}

    p1, p2, p3 = _patch_gates(manifest)
    with p1, p2, p3:
        prior_ctx = load_prior_handoff_context(prior_dir)
        assert prior_ctx["mode"] == "v1"
        assert prior_ctx["prior_handoff_revision"] == "rev_v1_ch04_xyz"

        with patch(
            "step01_v2.production.build_bound_handoff",
            side_effect=lambda ir, pl, _d: {
                "schema": "step01.director-handoff/1",
                "source_binding": {
                    "script_revision": "rev_v2_ch05_001",
                    "ir_sha256": plan_digest(ir),
                    "plan_sha256": plan_digest(pl),
                },
            },
        ):
            res = run_v2_chapter_pipeline(
                identity=identity,
                novel_text="值班员甲问：“封条还在吗？”",
                chapter_dir=out_dir,
                plan=plan,
                prior_dir=prior_dir,
                author_fn=stub_author,
                compile_patch_fn=lambda pkt: {"abstain": True},
                audit_patch_fn=lambda pkt: {"abstain": True},
                commit_fn=stub_commit,
                author_retries=1,
                verify_next_handoff=True,
            )

    assert len(attempts) == 2
    assert "INVALID_FUNCTIONAL_SCALE" in attempts[1]
    assert res["status"] == "COMMITTED"
    assert res["prior_handoff_mode"] == "v1"
    assert res["prior_handoff_revision"] == "rev_v1_ch04_xyz"
    assert res["next_handoff_ready"] is True
    persisted_ir = json.loads((out_dir / DIRECTOR_IR_FILENAME).read_text(encoding="utf-8"))
    assert plan_digest(persisted_ir) == res["ir_sha256"]
    assert (out_dir / DIRECTOR_HANDOFF_FILENAME).is_file()


def test_run_v2_pipeline_does_not_persist_ir_when_commit_blocks(tmp_path):
    out_dir = tmp_path / "chapter_005_block"
    ir_base, plan = _director2()
    identity = {"book_name": "测试卷", "book_index": 1, "chapter_index": 5}
    ir_base["identity"] = deepcopy(identity)

    def stub_commit(candidate, novel_text, *, plan, bind_identity, prior_handoff_revision, director_repair, audit_model):
        return candidate, {"status": "BLOCK", "detail": "audit blocked"}

    res = run_v2_chapter_pipeline(
        identity=identity,
        novel_text="值班员甲问：“封条还在吗？”",
        chapter_dir=out_dir,
        plan=plan,
        author_fn=lambda **kw: deepcopy(ir_base),
        compile_patch_fn=lambda pkt: {"abstain": True},
        audit_patch_fn=lambda pkt: {"abstain": True},
        commit_fn=stub_commit,
    )
    assert res["status"] == "BLOCK"
    assert res["next_handoff_ready"] is False
    assert not (out_dir / DIRECTOR_IR_FILENAME).exists()


def test_run_v2_pipeline_rejects_v1_handoff_violation_before_commit(tmp_path):
    prior_dir = tmp_path / "chapter_004"
    out_dir = tmp_path / "chapter_005"
    manifest = _seed_v1_chapter(
        prior_dir,
        book_name="测试卷",
        book_index=1,
        chapter_index=4,
        revision="rev_v1_ch04_xyz",
        characters={
            "值班员甲": {"alive": False, "persistent_states": [], "carried_props": [], "pose": ""},
        },
        lost_props=[],
        prop_owners=[],
    )
    ir_base, plan = _director2()
    identity = {"book_name": "测试卷", "book_index": 1, "chapter_index": 5}
    ir_base["identity"] = deepcopy(identity)

    commit_called = []
    p1, p2, p3 = _patch_gates(manifest)
    with p1, p2, p3, pytest.raises(SpatialIrError) as exc_info:
        run_v2_chapter_pipeline(
            identity=identity,
            novel_text="值班员甲问：“封条还在吗？”",
            chapter_dir=out_dir,
            plan=plan,
            prior_dir=prior_dir,
            author_fn=lambda **kw: deepcopy(ir_base),
            compile_patch_fn=lambda pkt: {"abstain": True},
            audit_patch_fn=lambda pkt: {"abstain": True},
            commit_fn=lambda *a, **kw: commit_called.append(True),
            author_retries=0,
        )
    assert exc_info.value.code == "HANDOFF_STATE_MISMATCH"
    assert not commit_called


def test_align_speech_window_durations_fixes_small_overrun_and_keeps_large_overrun():
    from step01_v2.chapter import compile_chapter
    from step01_v2.production import _align_speech_window_durations

    ir_base, plan = _director2()
    # Shrink speech[0] window slightly below deterministic speech gate estimate (150ms)
    shot0 = ir_base["shots"][0]
    orig_start = shot0["speech"][0]["start_ms"]
    orig_end = shot0["speech"][0]["end_ms"]
    # First confirm base compiles
    compile_chapter(ir_base, plan)

    # Dynamically compute the exact gate estimate (estimate_speech_duration, no 3s shot floor)
    from math import ceil
    from step01_script_gen.timecode import estimate_speech_duration
    from step01_v2.chapter import _locked_voices

    voices = _locked_voices(ir_base, plan)
    w0 = ir_base["shots"][0]["speech"][0]
    piece = voices[w0["voice_ref"]]["text"][w0["text_span"][0] : w0["text_span"][1]]
    need_ms = ceil(float(estimate_speech_duration(piece) or 0) * 1000)
    short_end = w0["start_ms"] + max(1, need_ms - 150)

    # Create a tiny overrun (150ms short of deterministic estimate, without mouth_blocks on shot 0)
    tight_ir = deepcopy(ir_base)
    tight_ir["shots"][0]["mouth_blocks"] = []
    tight_ir["shots"][0]["speech"][0]["end_ms"] = short_end
    with pytest.raises(SpatialIrError) as exc_info:
        compile_chapter(tight_ir, plan)
    assert exc_info.value.code == "speech_window_overflow_planned"

    # Deterministic alignment should expand window so compile_chapter succeeds
    aligned = _align_speech_window_durations(tight_ir, plan, max_extend_ms=2500)
    assert aligned["shots"][0]["speech"][0]["end_ms"] >= w0["start_ms"] + need_ms
    assert aligned["shots"][0]["duration_ms"] == aligned["shots"][0]["segments"][-1]["end_ms"]
    compile_chapter(aligned, plan)

    # Shots with mouth_blocks are NOT auto-adjusted (preserves mouth-block safety)
    blocked_ir = deepcopy(tight_ir)
    blocked_ir["shots"][0]["mouth_blocks"] = [
        {"actor_id": "a1", "start_ms": short_end + 10, "end_ms": short_end + 100, "reason": "drinking"}
    ]
    blocked_aligned = _align_speech_window_durations(blocked_ir, plan, max_extend_ms=2500)
    assert blocked_aligned["shots"][0]["speech"][0]["end_ms"] == short_end

    # Large overrun exceeding max_extend_ms is NOT silently stretched
    not_aligned = _align_speech_window_durations(tight_ir, plan, max_extend_ms=50)
    assert not_aligned["shots"][0]["speech"][0]["end_ms"] == short_end
    assert orig_end > orig_start


def test_step01_main_default_engine_is_v2_with_v1_rollback(monkeypatch):
    import step01_script_gen.main as step01_main
    from shared import run_scope

    monkeypatch.delenv("STEP01_ENGINE", raising=False)
    assert step01_main.resolve_step01_engine([]) == "v2"

    monkeypatch.setenv("STEP01_ENGINE", "v1")
    assert step01_main.resolve_step01_engine([]) == "v1"
    assert step01_main.resolve_step01_engine(["--step01-engine", "v2"]) == "v2"
    assert step01_main.resolve_step01_engine(["--step01-engine=v2"]) == "v2"
    assert step01_main.resolve_step01_engine(["--step01-engine=v1"]) == "v1"

    with pytest.raises(ValueError):
        step01_main.resolve_step01_engine(["--step01-engine", "v3"])
    with pytest.raises(ValueError):
        step01_main.resolve_step01_engine(["--step01-engine="])

    # bootstrap(..., step01_engine=True) writes STEP01_ENGINE
    monkeypatch.delenv("STEP01_ENGINE", raising=False)
    run_scope.bootstrap("test", argv=["--step01-engine", "v1"], step01_engine=True)
    assert os.environ.get("STEP01_ENGINE") == "v1"


def test_normalize_authored_ir_defaults_fills_flashbacks_and_remaps_vehicle_asset():
    from step01_v2.production import _normalize_authored_ir_defaults

    raw = {
        "actors": [{"id": "a1", "name": "甲"}, {"id": "a2", "name": "乙"}],
        "props": [{"id": "p1", "label": "信"}, {"id": "p2", "label": "剑"}],
        "spaces": [
            {"id": "road", "kind": "area", "regions": [{"id": "main"}]},
            {"id": "carriage_space", "kind": "vehicle", "scene_object": "carriage_asset", "regions": [{"id": "cabin"}]},
        ],
        "initial": {
            "actors": {"a1": {"space_id": "road", "region_id": "main"}},
            "props": {"p1": {"state": "unknown"}},
            "vehicle_locations": {"carriage_asset": {"space_id": "road", "region_id": "main"}},
        },
        "flashbacks": [
            {
                "id": "fb1",
                "initial": {
                    "actors": {"a1": {"space_id": "road", "region_id": "main"}},
                    "props": {"p1": {"state": "held", "actor_id": "a1"}},
                    "vehicle_locations": {"carriage_asset": {"space_id": "road", "region_id": "main"}},
                },
            }
        ],
    }

    norm = _normalize_authored_ir_defaults(raw)
    # Present initial.actors is NOT auto-filled (keep strict for present timeline)
    assert "a2" not in norm["initial"]["actors"]
    # Present & flashback vehicle_locations remapped from unique scene_object -> space.id
    assert norm["initial"]["vehicle_locations"] == {"carriage_space": {"space_id": "road", "region_id": "main"}}
    assert norm["flashbacks"][0]["initial"]["vehicle_locations"] == {
        "carriage_space": {"space_id": "road", "region_id": "main"}
    }
    # Flashback missing actors -> absent, missing props -> unknown
    assert norm["flashbacks"][0]["initial"]["actors"]["a2"] == {"state": "absent"}
    assert norm["flashbacks"][0]["initial"]["props"]["p2"] == {"state": "unknown"}

    # Ambiguous scene_object shared by two vehicle spaces is NOT remapped
    ambiguous = deepcopy(raw)
    ambiguous["spaces"].append(
        {"id": "carriage_space_2", "kind": "vehicle", "scene_object": "carriage_asset", "regions": [{"id": "cabin"}]}
    )
    norm_amb = _normalize_authored_ir_defaults(ambiguous)
    assert "carriage_asset" in norm_amb["initial"]["vehicle_locations"]
    assert "carriage_space" not in norm_amb["initial"]["vehicle_locations"]


def test_author_ir_in_place_targeted_repair_passes_previous_ir_on_retry(tmp_path):
    from step01_v2.production import OpenCodeTextAdapter

    ir_base, plan = _director2()
    identity = {"book_name": "测试卷", "book_index": 1, "chapter_index": 5}
    bundle = prepare_frozen_plan("值班员甲问：“封条还在吗？”", plan=plan)

    captured_prompts = []

    class _FakeService:
        def generate(self, req):
            captured_prompts.append(req.user_prompt)

            class _Res:
                success = True
                text = json.dumps(ir_base, ensure_ascii=False)

            return _Res()

    adapter = OpenCodeTextAdapter(service=_FakeService())
    adapter.author_ir(
        identity=identity,
        novel_text="值班员甲问：“封条还在吗？”",
        plan_bundle=bundle,
        retry_feedback="SPEAKER_VISIBILITY_CONFLICT @ shots[0].speech[0].speaker_visibility: test",
        previous_ir=ir_base,
    )
    assert len(captured_prompts) == 1
    assert "上轮已生成的导演 IR" in captured_prompts[0]
    assert "不要推倒重写整章" in captured_prompts[0]
    assert '"shots"' in captured_prompts[0]


def test_lightweight_plan_regen_feedback_embeds_previous_outline_for_in_place_repair():
    from step01_script_gen.lightweight_plan import _build_regen_feedback

    problems = [{"code": "lightweight_voice_kind_invalid", "path": "events[0].beats[0]", "reason": "bad kind"}]
    plain = _build_regen_feedback(problems)
    assert "请整稿重新输出" in plain

    prev = {"events": [{"title": "荷塘吹箫", "beats": [{"visual": "夕阳荷塘"}]}], "facts": []}
    targeted = _build_regen_feedback(problems, previous_outline=prev)
    assert "仅定向修正上述报错项" in targeted
    assert "荷塘吹箫" in targeted


def test_run_v2_pipeline_clears_previous_ir_when_same_error_repeats(tmp_path):
    out_dir = tmp_path / "chapter_005_stagnation"
    ir_base, plan = _director2()
    identity = {"book_name": "测试卷", "book_index": 1, "chapter_index": 5}
    ir_base["identity"] = deepcopy(identity)

    seen_prev_flags = []

    def stub_author(*, identity, novel_text, plan_bundle, prior_handoff=None, retry_feedback="", previous_ir=None):
        seen_prev_flags.append(previous_ir is not None)
        draft = deepcopy(ir_base)
        if len(seen_prev_flags) <= 2:
            # Repeat the exact same scale error on attempts 1 and 2 -> attempt 3 must clear previous_ir
            draft["scene_objects"] = [
                {"id": "bed0", "name": "木床", "category": "furniture", "subtype": "卧榻", "length_m": 0.9, "width_m": 0.4}
            ]
        return draft

    res = run_v2_chapter_pipeline(
        identity=identity,
        novel_text="值班员甲问：“封条还在吗？”",
        chapter_dir=out_dir,
        plan=plan,
        author_fn=stub_author,
        compile_patch_fn=lambda pkt: {"abstain": True},
        audit_patch_fn=lambda pkt: {"abstain": True},
        commit_fn=lambda cand, *a, **kw: (cand, {"status": "COMMITTED", "revision": "rev_stagnation_ok"}),
        author_retries=2,
        verify_next_handoff=False,
    )
    assert res["status"] == "COMMITTED"
    assert seen_prev_flags == [False, True, False]



def test_unparseable_author_response_retains_exact_request_and_raw_body(monkeypatch, tmp_path):
    from pathlib import Path
    from types import SimpleNamespace
    from step01_v2.production import OpenCodeTextAdapter
    from tests.step01_v2.test_r11_wp0_frozen_admission import _controlled_fixture

    novel, plan = _controlled_fixture()
    malformed = '{"shots": ['
    requests = []

    def generate(req):
        requests.append(req)
        return SimpleNamespace(success=True, text=malformed)

    monkeypatch.setattr(OpenCodeTextAdapter, "_get_service", lambda self: SimpleNamespace(generate=generate))
    with pytest.raises(ValueError, match="not valid JSON") as err:
        run_v2_chapter_pipeline(
            identity={"book_name": "测试卷", "book_index": 1, "chapter_index": 1},
            novel_text=novel, chapter_dir=tmp_path, plan=plan, two_stage_author=False,
            max_total_calls=1, author_retries=0,
        )
    evidence = json.loads(Path(err.value.evidence_path).read_text(encoding="utf-8"))
    assert len(requests) == len(evidence["calls"]) == 1
    assert evidence["calls"][0]["user_prompt"] == requests[0].user_prompt
    assert evidence["calls"][0]["raw_response"] == malformed
    assert evidence["run_id"] and evidence["plan_sha256"] == plan_digest(plan)
    assert not (tmp_path / DIRECTOR_IR_FILENAME).exists()


def _make_flashback_shot(shot_id: int, space_id: str, timeline: str | None = None, *, include_key: bool = True) -> dict:
    shot = {
        "shot_id": shot_id,
        "duration_ms": 4000,
        "frames": {
            "first": {"framing": {"space_id": space_id, "region_id": "main"}, "events": []},
            "last": {"framing": {"space_id": space_id, "region_id": "main"}, "events": []},
        },
    }
    if include_key:
        shot["timeline"] = timeline
    return shot


def test_normalize_continues_omitted_flashback_timeline_only_when_unambiguous():
    from step01_v2.production import _normalize_authored_ir_defaults

    base_ir = {
        "spaces": [
            {"id": "hall", "kind": "area", "regions": [{"id": "main"}]},
            {"id": "gate_fb", "kind": "area", "regions": [{"id": "main"}]},
            {"id": "shared_room", "kind": "area", "regions": [{"id": "main"}]},
        ],
        "actors": [{"id": "a1", "name": "甲"}],
        "props": [],
        "initial": {"actors": {"a1": {"space_id": "hall", "region_id": "main"}}, "props": {}},
        "flashbacks": [
            {
                "id": "fb_past",
                "initial": {"actors": {"a1": {"space_id": "gate_fb", "region_id": "main"}}, "props": {}},
            }
        ],
        "shots": [
            _make_flashback_shot(1, "hall", "present"),
            _make_flashback_shot(2, "gate_fb", "fb_past"),
            _make_flashback_shot(3, "gate_fb", include_key=False),  # omitted -> continue
            _make_flashback_shot(4, "gate_fb", ""),                 # empty -> continue
            _make_flashback_shot(5, "hall", include_key=False),     # before_space -> do NOT continue
        ],
    }
    norm = _normalize_authored_ir_defaults(base_ir)
    assert norm["shots"][0]["timeline"] == "present"
    assert norm["shots"][1]["timeline"] == "fb_past"
    assert norm["shots"][2]["timeline"] == "fb_past"
    assert norm["shots"][3]["timeline"] == "fb_past"
    assert "timeline" not in norm["shots"][4]

    # An inferred shot must not establish ownership of a new space on a second pass.
    ambiguous = deepcopy(base_ir)
    ambiguous["shots"][2]["frames"]["last"]["framing"]["space_id"] = "shared_room"
    ambiguous["shots"][3] = _make_flashback_shot(4, "shared_room", include_key=False)
    once = _normalize_authored_ir_defaults(ambiguous)
    assert _normalize_authored_ir_defaults(once) == once
    assert "timeline" not in once["shots"][3]

    # Space also framed in an explicit "present" shot must NOT trigger continuation
    shared_ir = deepcopy(base_ir)
    shared_ir["shots"] = [
        _make_flashback_shot(1, "hall", "present"),
        _make_flashback_shot(2, "shared_room", "fb_past"),
        _make_flashback_shot(3, "shared_room", include_key=False),
        _make_flashback_shot(4, "shared_room", "present"),
    ]
    norm_shared = _normalize_authored_ir_defaults(shared_ir)
    assert "timeline" not in norm_shared["shots"][2]

    # Explicit "present" after flashback must NEVER be overwritten
    explicit_ir = deepcopy(base_ir)
    explicit_ir["shots"] = [
        _make_flashback_shot(1, "hall", "present"),
        _make_flashback_shot(2, "gate_fb", "fb_past"),
        _make_flashback_shot(3, "gate_fb", "present"),
    ]
    norm_explicit = _normalize_authored_ir_defaults(explicit_ir)
    assert norm_explicit["shots"][2]["timeline"] == "present"


def test_unused_flashback_lane_blocked_preflight_zero_compile_repair(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "step01_script_gen.orchestrator.outline_structure.plan_acceptance_problems",
        lambda *a, **kw: [],
    )
    ir_base, plan = _director2()
    identity = {"book_name": "测试卷", "book_index": 1, "chapter_index": 5}
    ir_base["identity"] = deepcopy(identity)
    ir_base["flashbacks"] = [
        {
            "id": "fb_unused",
            "initial": {"actors": {}, "props": {}},
        }
    ]
    # Also introduce a separate compile-time scale error that WOULD trigger compile_patch_fn
    # if UNUSED_TIMELINE were NOT caught before compile_with_local_repair().
    ir_base["scene_objects"] = [
        {"id": "bed0", "name": "木床", "category": "furniture", "subtype": "卧榻", "length_m": 0.9, "width_m": 0.4}
    ]

    compile_calls = []

    def counting_compile_patch(pkt):
        compile_calls.append(pkt)
        return {"abstain": True}

    with pytest.raises(SpatialIrError) as err:
        run_v2_chapter_pipeline(
            identity=identity,
            novel_text="值班员甲问：“封条还在吗？”",
            chapter_dir=tmp_path / "unused_fb",
            plan=plan,
            author_fn=lambda **kw: deepcopy(ir_base),
            compile_patch_fn=counting_compile_patch,
            audit_patch_fn=lambda pkt: {"abstain": True},
            author_retries=0,
            verify_next_handoff=False,
        )
    assert err.value.code == "UNUSED_TIMELINE"
    assert compile_calls == []


def test_explicit_present_after_flashback_blocked_preflight_zero_compile_repair(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "step01_script_gen.orchestrator.outline_structure.plan_acceptance_problems",
        lambda *a, **kw: [],
    )
    ir_base, plan = _director2()
    identity = {"book_name": "测试卷", "book_index": 1, "chapter_index": 5}
    ir_base["identity"] = deepcopy(identity)
    first_space = ir_base["spaces"][0]["id"]
    first_region = ir_base["spaces"][0]["regions"][0]["id"]
    actor_id = ir_base["actors"][0]["id"]

    ir_base["spaces"].append({"id": "fb_only_space", "kind": "area", "regions": [{"id": "main"}]})
    ir_base["scene_objects"] = [
        {"id": "bed0", "name": "木床", "category": "furniture", "subtype": "卧榻", "length_m": 0.9, "width_m": 0.4}
    ]
    ir_base["flashbacks"] = [
        {
            "id": "fb_lane",
            "initial": {
                "actors": {actor_id: {"space_id": "fb_only_space", "region_id": "main"}},
                "props": {},
            },
        }
    ]
    base_shot = deepcopy(ir_base["shots"][0])
    fb_shot = deepcopy(base_shot)
    fb_shot["shot_id"] = 2
    fb_shot["timeline"] = "fb_lane"
    fb_shot["speech"] = []
    fb_shot["frames"]["first"]["framing"]["space_id"] = "fb_only_space"
    fb_shot["frames"]["first"]["framing"]["region_id"] = "main"
    fb_shot["frames"]["first"]["events"] = []
    fb_shot["frames"]["last"]["framing"]["space_id"] = "fb_only_space"
    fb_shot["frames"]["last"]["framing"]["region_id"] = "main"
    fb_shot["frames"]["last"]["events"] = []

    after_shot = deepcopy(fb_shot)
    after_shot["shot_id"] = 3
    after_shot["timeline"] = "present"  # Explicit present while still in fb_only_space!

    ir_base["shots"][0]["frames"]["last"]["framing"]["space_id"] = first_space
    ir_base["shots"][0]["frames"]["last"]["framing"]["region_id"] = first_region
    ir_base["shots"].extend([fb_shot, after_shot])

    compile_calls = []

    def counting_compile_patch(pkt):
        compile_calls.append(pkt)
        return {"abstain": True}

    with pytest.raises(SpatialIrError) as err:
        run_v2_chapter_pipeline(
            identity=identity,
            novel_text="值班员甲问：“封条还在吗？”",
            chapter_dir=tmp_path / "explicit_present_fb",
            plan=plan,
            author_fn=lambda **kw: deepcopy(ir_base),
            compile_patch_fn=counting_compile_patch,
            audit_patch_fn=lambda pkt: {"abstain": True},
            author_retries=0,
            verify_next_handoff=False,
        )
    assert err.value.code == "FLASHBACK_PREMATURE_RETURN"
    assert compile_calls == []


def test_persist_failure_records_preaudit_findings(monkeypatch, tmp_path):
    from pathlib import Path

    monkeypatch.setattr(
        "step01_script_gen.orchestrator.outline_structure.plan_acceptance_problems",
        lambda *a, **kw: [],
    )
    ir_base, plan = _director2()
    identity = {"book_name": "测试卷", "book_index": 1, "chapter_index": 5}
    ir_base["identity"] = deepcopy(identity)

    fake_findings = [
        {"code": "FLASHBACK_REQUIRED_ACTOR_ABSENT", "severity": "hard", "path": "flashbacks", "detail": "missing actor"},
        {"code": "other_advisory", "severity": "advisory", "path": "shots[0]", "detail": "note"},
    ]
    monkeypatch.setattr(
        "step01_v2.production.check_compiled_preaudit_readiness",
        lambda *a, **kw: fake_findings,
    )

    with pytest.raises(SpatialIrError) as err:
        run_v2_chapter_pipeline(
            identity=identity,
            novel_text="值班员甲问：“封条还在吗？”",
            chapter_dir=tmp_path / "preaudit_fb_fail",
            plan=plan,
            author_fn=lambda **kw: deepcopy(ir_base),
            compile_patch_fn=lambda pkt: {"abstain": True},
            audit_patch_fn=lambda pkt: {"abstain": True},
            author_retries=0,
            verify_next_handoff=False,
        )
    assert err.value.code == "FLASHBACK_REQUIRED_ACTOR_ABSENT"
    evidence = json.loads(Path(err.value.evidence_path).read_text(encoding="utf-8"))
    assert evidence["preaudit_findings"] == fake_findings


def test_normalize_maps_return_timeline_main_to_present_unless_registered():
    from step01_v2.production import _normalize_authored_ir_defaults

    ir = {
        "spaces": [{"id": "hall", "kind": "area", "regions": [{"id": "main"}]}],
        "actors": [{"id": "a1", "name": "甲"}],
        "props": [],
        "initial": {"actors": {"a1": {"space_id": "hall", "region_id": "main"}}, "props": {}},
        "flashbacks": [
            {
                "id": "fb_past",
                "initial": {"actors": {"a1": {"state": "absent"}}, "props": {}},
                "span": {"start_shot_index": 1, "end_shot_index": 2, "return_timeline": "main", "required_actor_ids": []},
            }
        ],
        "shots": [
            _make_flashback_shot(1, "hall", "present"),
            _make_flashback_shot(2, "hall", "fb_past"),
        ],
    }
    norm = _normalize_authored_ir_defaults(ir)
    assert norm["flashbacks"][0]["span"]["return_timeline"] == "present"

    # Counterexample: when a flashback is actually registered with id "main", do NOT overwrite.
    ir_registered_main = deepcopy(ir)
    ir_registered_main["flashbacks"].append(
        {"id": "main", "initial": {"actors": {"a1": {"state": "absent"}}, "props": {}}}
    )
    norm_main = _normalize_authored_ir_defaults(ir_registered_main)
    assert norm_main["flashbacks"][0]["span"]["return_timeline"] == "main"


def test_flashback_prompts_specify_zero_based_span_and_present_return():
    from step01_v2.author_skeleton import AUTHOR_SKELETON_PROMPT
    from step01_v2.authoring import AUTHOR_PROMPT

    for prompt in (AUTHOR_PROMPT, AUTHOR_SKELETON_PROMPT):
        assert "0-based" in prompt
        assert '"present"' in prompt
        assert "timeline" in prompt
        assert "不要写" in prompt or "而非" in prompt


def test_preflight_premature_return_includes_actionable_guidance():
    from step01_v2.production import _preflight_flashback_structure

    ir = {
        "spaces": [
            {"id": "hall", "kind": "area", "regions": [{"id": "main"}]},
            {"id": "fb_room", "kind": "area", "regions": [{"id": "main"}]},
        ],
        "actors": [{"id": "a1", "name": "甲"}],
        "props": [],
        "initial": {"actors": {"a1": {"space_id": "hall", "region_id": "main"}}, "props": {}},
        "flashbacks": [
            {
                "id": "fb_past",
                "initial": {"actors": {"a1": {"space_id": "fb_room", "region_id": "main"}}, "props": {}},
            }
        ],
        "shots": [
            _make_flashback_shot(1, "hall", "present"),
            _make_flashback_shot(2, "fb_room", "fb_past"),
            _make_flashback_shot(3, "fb_room", "present"),
        ],
    }
    with pytest.raises(SpatialIrError) as err:
        _preflight_flashback_structure(ir)
    assert err.value.code == "FLASHBACK_PREMATURE_RETURN"
    msg = str(err.value)
    assert "timeline" in msg
    assert "0-based" in msg
    assert "present" in msg
    assert "frames.first.events 必须为 []" in msg
    assert "enter/move" not in msg


def test_flashback_return_to_anchored_vehicle_space_not_premature_return():
    from step01_v2.compiler import validate_flashback_spans

    def _base_ir(before_sp: str, after_sp: str, later_sp: str, vehicle_loc_sp: str = "bay", pre_move_to: str | None = None):
        first_shot = _make_flashback_shot(1, before_sp, "present")
        if pre_move_to:
            first_shot["frames"]["last"]["events"] = [
                {
                    "op": "move_vehicle",
                    "space_id": "boat",
                    "to": {"space_id": pre_move_to, "region_id": "main"},
                    "basis": "靠岸",
                }
            ]
        return {
            "spaces": [
                {"id": "bay", "kind": "area", "regions": [{"id": "main"}]},
                {"id": "dock", "kind": "area", "regions": [{"id": "main"}]},
                {"id": "boat", "kind": "vehicle", "scene_object": "boat_obj", "regions": [{"id": "main"}]},
                {"id": "fb_room", "kind": "area", "regions": [{"id": "main"}]},
            ],
            "actors": [{"id": "a1", "name": "甲"}],
            "props": [],
            "initial": {
                "actors": {"a1": {"space_id": "bay", "region_id": "main"}},
                "props": {},
                "vehicle_locations": {"boat": {"space_id": vehicle_loc_sp, "region_id": "main"}},
            },
            "flashbacks": [
                {
                    "id": "fb_past",
                    "initial": {"actors": {"a1": {"space_id": "fb_room", "region_id": "main"}}, "props": {}},
                }
            ],
            "shots": [
                first_shot,
                _make_flashback_shot(2, "fb_room", "fb_past"),
                _make_flashback_shot(3, after_sp, "present"),
                _make_flashback_shot(4, later_sp, "present"),
            ],
        }

    # bay -> flashback -> boat -> bay (boat anchored in bay)
    assert not any(
        it.get("code") == "FLASHBACK_PREMATURE_RETURN"
        for it in validate_flashback_spans(_base_ir("bay", "boat", "bay"))
    )
    # Reverse: boat -> flashback -> bay -> boat (boat anchored in bay)
    assert not any(
        it.get("code") == "FLASHBACK_PREMATURE_RETURN"
        for it in validate_flashback_spans(_base_ir("boat", "bay", "boat"))
    )
    # Dynamic move_vehicle before flashback: boat moved bay -> dock
    assert not any(
        it.get("code") == "FLASHBACK_PREMATURE_RETURN"
        for it in validate_flashback_spans(_base_ir("dock", "boat", "dock", vehicle_loc_sp="bay", pre_move_to="dock"))
    )
    # Once boat moved away to dock, bay <-> boat is no longer linked
    assert any(
        it.get("code") == "FLASHBACK_PREMATURE_RETURN"
        for it in validate_flashback_spans(_base_ir("bay", "boat", "bay", vehicle_loc_sp="bay", pre_move_to="dock"))
    )


def test_flashback_return_to_unlinked_external_space_still_premature_return():
    from step01_v2.compiler import validate_flashback_spans

    ir = {
        "spaces": [
            {"id": "bay", "kind": "area", "regions": [{"id": "main"}]},
            {"id": "yang_gate", "kind": "area", "regions": [{"id": "main"}]},
            {"id": "fb_room", "kind": "area", "regions": [{"id": "main"}]},
        ],
        "actors": [{"id": "a1", "name": "甲"}],
        "props": [],
        "initial": {
            "actors": {"a1": {"space_id": "bay", "region_id": "main"}},
            "props": {},
        },
        "flashbacks": [
            {
                "id": "fb_past",
                "initial": {"actors": {"a1": {"space_id": "fb_room", "region_id": "main"}}, "props": {}},
            }
        ],
        "shots": [
            _make_flashback_shot(1, "bay", "present"),
            _make_flashback_shot(2, "fb_room", "fb_past"),
            _make_flashback_shot(3, "yang_gate", "present"),
            _make_flashback_shot(4, "bay", "present"),
        ],
    }
    issues = validate_flashback_spans(ir)
    assert any(it.get("code") == "FLASHBACK_PREMATURE_RETURN" and it.get("shot_index") == 2 for it in issues)


def test_flashback_boundary_repair_only_extends_omissions_and_matching_span(monkeypatch, tmp_path):
    from step01_v2.production import _preflight_flashback_structure, apply_flashback_boundary_repair

    monkeypatch.setattr(
        "step01_script_gen.orchestrator.outline_structure.plan_acceptance_problems",
        lambda *a, **kw: [],
    )
    ir_base, plan = _director2()
    identity = {"book_name": "测试卷", "book_index": 1, "chapter_index": 5}
    ir_base["identity"] = deepcopy(identity)
    first_space = ir_base["spaces"][0]["id"]
    actor_id = ir_base["actors"][0]["id"]
    ir_base["spaces"].append({"id": "fb_only_space", "kind": "area", "regions": [{"id": "main"}]})
    ir_base["flashbacks"] = [
        {
            "id": "fb_lane",
            "initial": {
                "actors": {actor_id: {"space_id": "fb_only_space", "region_id": "main"}},
                "props": {},
            },
            "span": {"start_shot_index": 1, "end_shot_index": 1, "return_timeline": "present", "required_actor_ids": [actor_id]},
        }
    ]
    base_shot = deepcopy(ir_base["shots"][0])
    fb_shot = deepcopy(base_shot)
    fb_shot.pop("shot_id", None)
    fb_shot["timeline"] = "fb_lane"
    fb_shot["speech"] = []
    fb_shot["frames"]["first"]["framing"] = {"space_id": "fb_only_space", "coverage": "full"}
    fb_shot["frames"]["first"]["events"] = []
    fb_shot["frames"]["last"]["framing"] = {"space_id": "fb_only_space", "coverage": "full"}
    fb_shot["frames"]["last"]["events"] = []

    after_shot = deepcopy(fb_shot)
    after_shot["timeline"] = "present"

    ir_base["shots"][0]["frames"]["last"]["framing"] = {"space_id": first_space, "coverage": "full"}
    fb_idx = len(ir_base["shots"])
    after_idx = fb_idx + 1
    ir_base["flashbacks"][0]["span"]["start_shot_index"] = fb_idx
    ir_base["flashbacks"][0]["span"]["end_shot_index"] = fb_idx
    ir_base["shots"].extend([fb_shot, after_shot])

    response = {"action": "extend_flashback", "end_shot_index": after_idx}

    def extend():
        return apply_flashback_boundary_repair(
            ir_base, timeline_id="fb_lane", b_end=fb_idx, response=response,
        )

    # Explicit present is never editable, with or without a declaration.
    assert extend() is None
    declared = ir_base["flashbacks"][0].pop("span")
    assert extend() is None

    # A different past location is ambiguous. Only the scoped edit may assign it.
    after_shot.pop("timeline")
    ir_base["spaces"].append({"id": "second_room", "kind": "area", "regions": [{"id": "main"}]})
    for key in ("first", "last"):
        after_shot["frames"][key]["framing"]["space_id"] = "second_room"
    original_snapshot = deepcopy(ir_base)
    expected = deepcopy(ir_base)
    expected["shots"][after_idx]["timeline"] = "fb_lane"
    assert extend() == expected
    assert ir_base == original_snapshot
    for invalid in (None, {}, {**declared, "end_shot_index": True},
                    {**declared, "start_shot_index": 0}, {**declared, "return_timeline": "other"}):
        ir_base["flashbacks"][0]["span"] = invalid
        assert extend() is None
    ir_base["flashbacks"][0]["span"] = declared
    original_snapshot = deepcopy(ir_base)
    expected["flashbacks"][0]["span"] = {**declared, "end_shot_index": after_idx}
    repaired = extend()
    assert repaired == expected
    assert ir_base == original_snapshot
    _preflight_flashback_structure(repaired)

    # Through pipeline entry: boundary repair packet issued once and pipeline gets past preflight
    seen_packets = []

    def stub_compile_patch(pkt):
        seen_packets.append(pkt)
        if pkt.get("repair_kind") == "flashback_boundary_repair":
            return {"action": "extend_flashback", "end_shot_index": after_idx}
        return {"abstain": True}

    res = run_v2_chapter_pipeline(
        identity=identity,
        novel_text="值班员甲问：“封条还在吗？”",
        chapter_dir=tmp_path / "fb_boundary_ok",
        plan=plan,
        author_fn=lambda **kw: deepcopy(ir_base),
        compile_patch_fn=stub_compile_patch,
        audit_patch_fn=lambda pkt: {"abstain": True},
        commit_fn=lambda cand, *a, **kw: (cand, {"status": "COMMITTED", "revision": "rev_fb_ext"}),
        author_retries=0,
        verify_next_handoff=False,
    )
    assert res["status"] == "COMMITTED"
    assert [p["repair_kind"] for p in seen_packets] == ["flashback_boundary_repair"]
    assert seen_packets[0]["allowed_end_shot_indices"] == [after_idx]
    assert res["call_counters"]["compile_patch_calls"] == 1

    for limit, total in [(0, 5), (1, 2)]:
        with pytest.raises(SpatialIrError) as err:
            run_v2_chapter_pipeline(
                identity=identity, novel_text="原文", chapter_dir=tmp_path / f"budget_{limit}",
                plan=plan, author_fn=lambda **kw: deepcopy(ir_base), compile_patch_fn=stub_compile_patch,
                commit_fn=lambda *a, **kw: pytest.fail("must not submit"), compile_limit=limit,
                max_total_calls=total, author_retries=0, verify_next_handoff=False,
            )
        assert err.value.code == "FLASHBACK_PREMATURE_RETURN"
        assert err.value.call_counters["compile_patch_calls"] == 0
        assert len(seen_packets) == 1


def test_flashback_boundary_repair_rejects_abstain_oob_and_extra_keys():
    from step01_v2.production import apply_flashback_boundary_repair

    ir = {
        "spaces": [
            {"id": "hall", "kind": "area", "regions": [{"id": "main"}]},
            {"id": "fb_room", "kind": "area", "regions": [{"id": "main"}]},
        ],
        "actors": [{"id": "a1", "name": "甲"}],
        "props": [],
        "initial": {"actors": {"a1": {"space_id": "hall", "region_id": "main"}}, "props": {}},
        "flashbacks": [
            {
                "id": "fb_past",
                "initial": {"actors": {"a1": {"space_id": "fb_room", "region_id": "main"}}, "props": {}},
                "span": {"start_shot_index": 1, "end_shot_index": 1, "return_timeline": "present", "required_actor_ids": []},
            }
        ],
        "shots": [
            _make_flashback_shot(1, "hall", "present"),
            _make_flashback_shot(2, "fb_room", "fb_past"),
            _make_flashback_shot(3, "fb_room", "present"),
        ],
    }
    ir["shots"][2].pop("timeline")
    ir["flashbacks"][0].pop("span")
    snap = deepcopy(ir)
    bad_responses = [
        {"abstain": True},
        {"action": "extend_flashback", "end_shot_index": 1},        # not > b_end
        {"action": "extend_flashback", "end_shot_index": 3},        # >= len(shots)
        {"action": "extend_flashback", "end_shot_index": True},     # bool not int
        {"action": "extend_flashback", "end_shot_index": 2, "extra": 1},
        {"action": "other", "end_shot_index": 2},
        "invalid",
    ]
    for resp in bad_responses:
        assert apply_flashback_boundary_repair(ir, timeline_id="fb_past", b_end=1, response=resp) is None
        assert ir == snap


def test_flashback_error_clears_previous_ir_on_author_retry(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "step01_script_gen.orchestrator.outline_structure.plan_acceptance_problems",
        lambda *a, **kw: [],
    )
    ir_base, plan = _director2()
    identity = {"book_name": "测试卷", "book_index": 1, "chapter_index": 5}
    ir_base["identity"] = deepcopy(identity)
    first_space = ir_base["spaces"][0]["id"]
    first_region = ir_base["spaces"][0]["regions"][0]["id"]
    actor_id = ir_base["actors"][0]["id"]
    ir_bad = deepcopy(ir_base)
    ir_bad["spaces"].append({"id": "fb_only_space", "kind": "area", "regions": [{"id": "main"}]})
    ir_bad["flashbacks"] = [
        {
            "id": "fb_lane",
            "initial": {
                "actors": {actor_id: {"space_id": "fb_only_space", "region_id": "main"}},
                "props": {},
            },
        }
    ]
    fb_shot = deepcopy(ir_bad["shots"][0])
    fb_shot["shot_id"] = 2
    fb_shot["timeline"] = "fb_lane"
    fb_shot["speech"] = []
    fb_shot["frames"]["first"]["framing"]["space_id"] = "fb_only_space"
    fb_shot["frames"]["first"]["framing"]["region_id"] = "main"
    fb_shot["frames"]["first"]["events"] = []
    fb_shot["frames"]["last"]["framing"]["space_id"] = "fb_only_space"
    fb_shot["frames"]["last"]["framing"]["region_id"] = "main"
    fb_shot["frames"]["last"]["events"] = []
    after_shot = deepcopy(fb_shot)
    after_shot["shot_id"] = 3
    after_shot["timeline"] = "present"
    ir_bad["shots"][0]["frames"]["last"]["framing"]["space_id"] = first_space
    ir_bad["shots"][0]["frames"]["last"]["framing"]["region_id"] = first_region
    ir_bad["shots"].extend([fb_shot, after_shot])

    seen_prev = []

    def stub_author(*, identity, novel_text, plan_bundle, prior_handoff=None, retry_feedback="", previous_ir=None):
        seen_prev.append(previous_ir is not None)
        return deepcopy(ir_bad if len(seen_prev) == 1 else ir_base)

    res = run_v2_chapter_pipeline(
        identity=identity,
        novel_text="值班员甲问：“封条还在吗？”",
        chapter_dir=tmp_path / "fb_deanchor",
        plan=plan,
        author_fn=stub_author,
        compile_patch_fn=lambda pkt: {"abstain": True},
        audit_patch_fn=lambda pkt: {"abstain": True},
        commit_fn=lambda cand, *a, **kw: (cand, {"status": "COMMITTED", "revision": "rev_fb_deanchor"}),
        author_retries=1,
        verify_next_handoff=False,
    )
    assert res["status"] == "COMMITTED"
    assert seen_prev == [False, False]


def test_authoring_voice_index_exposes_legal_split_spans_for_long_narration():
    from step01_script_gen.plan_feasibility import _estimate_duration
    from step01_v2.authoring import authoring_voice_index

    long_narration = (
        "可是谁知从第二年起，这人便有如神助一般，不管是经商种地养马开矿，"
        "简直是无往而不利，家中迅速置办起了店铺、作坊、田地、马场……，"
        "财富像滚雪团一般暴增，如今已跻身城中十大豪门之列了。"
    )
    _, plan = _director2()
    short_dialogue = plan["dialogue_lines"][0]
    plan["narration_lines"] = [{"text": long_narration, "source": long_narration, "fact_refs": [1]}]
    plan["voice_units"].append(
        {"unit_uid": "n_long", "source_kind": "narration", "speaker": "旁白", "echo_text": long_narration}
    )
    plan["speech"]["voices"]["N1"] = {"voice_delivery": "narration", "unit_uid": "n_long"}

    rows = authoring_voice_index(plan)
    by_text = {row["text"]: row for row in rows}
    assert long_narration in by_text and short_dialogue in by_text

    n_row = by_text[long_narration]
    assert n_row["must_split_across_shots"] is True
    assert n_row["min_shots"] >= 2
    spans = n_row["legal_split_spans"]
    assert len(spans) == n_row["min_shots"]
    assert spans[0][0] == 0 and spans[-1][1] == len(long_narration)
    for i in range(len(spans) - 1):
        assert spans[i][1] == spans[i + 1][0]
    assert "".join(long_narration[s:e] for s, e in spans) == long_narration
    for s, e in spans:
        assert float(_estimate_duration(long_narration[s:e]) or 0.0) <= 14.4 + 0.01

    d_row = by_text[short_dialogue]
    assert "must_split_across_shots" not in d_row
    assert "min_shots" not in d_row
    assert "legal_split_spans" not in d_row


def test_author_prompt_mentions_must_split_across_shots_and_legal_split_spans():
    from step01_v2.authoring import AUTHOR_PROMPT

    assert "must_split_across_shots" in AUTHOR_PROMPT
    assert "legal_split_spans" in AUTHOR_PROMPT


@pytest.mark.parametrize("prefix", ["", "甲道：", "甲道:"])
@pytest.mark.parametrize("cap, length", [(10, 23), (15, 43)])
def test_director_voice_spans_use_original_coordinates_and_active_cap(monkeypatch, prefix, cap, length):
    from step01_script_gen import timecode
    from step01_script_gen.plan_feasibility_parts.voice_represent import find_legal_split
    from step01_v2.authoring import authoring_voice_index

    monkeypatch.setattr(timecode, "active_video_duration_cap", lambda: cap)
    _, plan = _director2()
    # The same clause repeats, and a prefix may have a non-normalized colon.
    clause = "甲" * length + "。"
    line = prefix + clause * 2
    plan["dialogue_lines"][0] = line
    plan["voice_units"][0]["echo_text"] = line
    voice = authoring_voice_index(plan)[0]
    assert timecode._estimate_duration(line) > cap
    assert voice["must_split_across_shots"] and voice["min_shots"] == 2
    mid = len(prefix + clause)
    assert voice["legal_split_spans"] == [[0, mid], [mid, len(line)]]
    assert "".join(line[i:j] for i, j in voice["legal_split_spans"]) == line
    assert find_legal_split(line) == [prefix.replace(":", "：") + clause] * 2
    if cap == 10:
        monkeypatch.setattr(timecode, "active_video_duration_cap", lambda: 15)
        assert "legal_split_spans" not in authoring_voice_index(plan)[0]


def test_flashback_extension_is_confined_to_shown_omissions_and_revalidated():
    from step01_v2 import production as prod

    def shot(index, space, lane=None):
        return _make_flashback_shot(index, space, lane, include_key=lane is not None)

    ir = {"flashbacks": [{"id": "past"}], "shots": [
        shot(0, "hall", "present"), shot(1, "room", "past"),
        shot(2, "alley"), shot(3, "yard"), shot(4, "road"), shot(5, "field"), shot(6, "hall"),
    ]}

    def extend(end):
        return prod.apply_flashback_boundary_repair(
            ir, timeline_id="past", b_end=1, response={"action": "extend_flashback", "end_shot_index": end},
        )

    snapshot = deepcopy(ir)
    issue = prod.validate_flashback_spans(ir)[0]
    packet = prod.build_flashback_boundary_repair_packet(ir, issue)
    assert packet is None  # No feasible end within the three-shot request limit.
    assert extend(5) is None  # inside chapter but not in request
    final = ir["shots"].pop()
    terminal = deepcopy(ir)
    assert prod.build_flashback_boundary_repair_packet(ir, issue)["allowed_end_shot_indices"] == [5]
    assert extend(5)["shots"][5]["timeline"] == "past"
    assert extend(4) is None and ir == terminal
    for lane in ("present", "another_lane"):
        ir["shots"][5]["timeline"] = lane
        assert extend(5) is None
    ir["shots"][5] = shot(5, "hall")
    assert extend(5) is None
    ir["shots"][5] = terminal["shots"][5]
    ir["shots"].append(final)
    assert extend(4) is None  # return still unlinked
    assert ir == snapshot
    for lane in ("present", "another_lane"):
        ir["shots"][3]["timeline"] = lane
        assert extend(3) is None and extend(4) is None
    ir["shots"][3] = shot(3, "hall")
    assert prod.build_flashback_boundary_repair_packet(ir, issue)["allowed_end_shot_indices"] == [2]
    assert extend(2)["shots"][2]["timeline"] == "past"
    assert extend(4) is None  # do not cross a legal return, even without a tag


def test_vehicle_return_with_shared_past_space_and_two_moving_vehicles():
    from step01_v2 import production as prod

    def move(vid, area):
        return {"op": "move_vehicle", "space_id": vid, "to": {"space_id": area, "region_id": "main"}}

    def boat(vid):
        return {"id": vid, "kind": "vehicle", "scene_object": "obj_" + vid}

    ir = {"spaces": [boat("one"), boat("two")],
          "initial": {"vehicle_locations": {"one": {"space_id": "bay"}, "two": {"space_id": "dock"}}},
          "flashbacks": [{"id": "past"}],
          "shots": [_make_flashback_shot(0, "bay", "present"),
                    _make_flashback_shot(1, "two", "past"),
                    _make_flashback_shot(2, "two", include_key=False)]}
    ir["shots"][0]["frames"]["last"]["events"] = [move("one", "dock"), move("two", "bay")]
    ir["shots"][1]["frames"]["last"]["events"] = [move("two", "dock")]
    normalized = prod._normalize_authored_ir_defaults(ir)
    assert "timeline" not in normalized["shots"][2]
    assert prod.validate_flashback_spans(normalized) == []
    ir["shots"][2]["timeline"] = "present"
    assert prod.validate_flashback_spans(ir) == []
    for unlinked in ("one", "other_area"):
        ir["shots"][2] = _make_flashback_shot(2, unlinked, "present")
        assert prod.validate_flashback_spans(ir)[0]["code"] == "FLASHBACK_PREMATURE_RETURN"


def test_duration_infeasible_fails_fast_without_compile_patch_and_clears_previous_ir(tmp_path, monkeypatch):
    """WP1: an overlong draft must not spend compile repairs or echo its IR back to the author."""
    from step01_v2 import production as prod_mod

    monkeypatch.setattr(prod_mod, "_effective_duration_limits", lambda: (170.0, 15.0))
    ir, plan = _director2()
    # 50 silent shots: 49*3500 + 3500 = 175000ms. Only the final shot has 1000ms
    # of tail slack, so the deterministic floor is 174000ms (deficit 4000ms).
    overlong_ir = {
        "spaces": [],
        "actors": [],
        "props": [],
        "initial": {"actors": {}, "props": {}},
        "shots": [
            {
                "duration_ms": 3500,
                "frames": {},
                "segments": [],
                "beat_refs": [1],
                "visual": {},
            }
            for _ in range(50)
        ],
    }
    seen_author_calls: list[dict] = []
    compile_packets: list[dict] = []

    def stub_author(**kwargs):
        seen_author_calls.append({
            "retry_feedback": kwargs.get("retry_feedback", ""),
            "has_previous_ir": "previous_ir" in kwargs,
            "previous_ir": kwargs.get("previous_ir"),
        })
        return deepcopy(overlong_ir)

    def stub_compile_patch(packet):
        compile_packets.append(packet)
        return {"abstain": True}

    def stub_commit(*_args, **_kwargs):
        pytest.fail("duration-infeasible drafts must never reach commit")

    with pytest.raises(SpatialIrError) as caught:
        run_v2_chapter_pipeline(
            identity=deepcopy(ir["identity"]),
            novel_text="测试原文",
            chapter_dir=tmp_path,
            plan=plan,
            author_fn=stub_author,
            compile_patch_fn=stub_compile_patch,
            audit_patch_fn=lambda _pkt: {"abstain": True},
            commit_fn=stub_commit,
            compile_limit=4,
            author_retries=1,
            max_total_calls=5,
            verify_next_handoff=False,
        )

    err = caught.value
    assert err.code == "DURATION_INFEASIBLE"
    assert err.path == "shots"
    assert compile_packets == []
    assert err.call_counters["compile_patch_calls"] == 0
    assert err.call_counters["author_attempts"] == 2
    assert len(seen_author_calls) == 2
    assert seen_author_calls[0]["retry_feedback"] == ""
    assert seen_author_calls[0]["has_previous_ir"] is False
    # The overloaded skeleton must not be echoed back as previous_ir.
    assert seen_author_calls[1]["has_previous_ir"] is False
    assert seen_author_calls[1]["previous_ir"] is None
    retry_feedback = seen_author_calls[1]["retry_feedback"]
    assert "DURATION_INFEASIBLE" in retry_feedback
    for token in (
        "min_total_ms=174000",
        "ceiling_ms=170000",
        "deficit_ms=4000",
        "shot_count=50",
        "silent_shot_count=50",
    ):
        assert token in retry_feedback
        assert token in str(err)
    for phrase in ("合并相邻无声", "并入相邻有声镜头", "严禁删改冻结声音原文"):
        assert phrase in retry_feedback
        assert phrase in str(err)


def _phase3e_shot(
    space_id: str,
    timeline: str | None = None,
    *,
    include_key: bool = True,
    additional_views: list[dict] | None = None,
    visual_note: str = "",
) -> dict:
    framing: dict = {"space_id": space_id, "coverage": "full"}
    if additional_views:
        framing["additional_views"] = additional_views
    shot: dict = {
        "duration_ms": 4000,
        "frames": {
            "first": {"framing": deepcopy(framing), "visual_note": visual_note, "events": []},
            "last": {"framing": deepcopy(framing), "visual_note": visual_note, "events": []},
        },
    }
    if include_key:
        shot["timeline"] = timeline
    return shot


def test_phase3e_multi_present_spaces_return_to_anchored_boat():
    """WP8 Attempt 2 isomorphic: bay(+boat) -> field_road -> yangxu_rise -> yang_house(omitted) -> boat."""
    from step01_v2.compiler import validate_flashback_spans
    from step01_v2.production import (
        _preflight_flashback_structure,
        apply_flashback_boundary_repair,
        build_flashback_boundary_repair_packet,
    )

    ir = {
        "spaces": [
            {"id": "bay", "kind": "area", "regions": [{"id": "water"}]},
            {"id": "boat", "kind": "vehicle", "scene_object": "boat_obj", "regions": [{"id": "bow"}]},
            {"id": "field_road", "kind": "area", "regions": [{"id": "path"}]},
            {"id": "study", "kind": "area", "regions": [{"id": "desk"}]},
            {"id": "academy", "kind": "area", "regions": [{"id": "gate"}]},
            {"id": "yang_house", "kind": "area", "regions": [{"id": "front"}]},
        ],
        "actors": [{"id": "a1", "name": "人物甲"}],
        "props": [],
        "initial": {
            "actors": {"a1": {"space_id": "boat", "region_id": "bow"}},
            "props": {},
            "vehicle_locations": {"boat": {"space_id": "bay", "region_id": "water"}},
        },
        "flashbacks": [
            {
                "id": "yangxu_rise",
                "initial": {"actors": {"a1": {"space_id": "study", "region_id": "desk"}}, "props": {}},
                "span": {"start_shot_index": 2, "end_shot_index": 3, "return_timeline": "present", "required_actor_ids": ["a1"]},
            }
        ],
        "shots": [
            _phase3e_shot("bay", include_key=False, additional_views=[{"space_id": "boat", "coverage": "full"}], visual_note="水湾小舟"),
            _phase3e_shot("field_road", include_key=False, visual_note="田埂张望"),
            _phase3e_shot("study", "yangxu_rise", visual_note="接手账册"),
            _phase3e_shot("academy", "yangxu_rise", visual_note="府学题名"),
            _phase3e_shot("yang_house", include_key=False, visual_note="府门挡媒人"),
            _phase3e_shot("boat", include_key=False, visual_note="小舟停在老柳下"),
        ],
    }

    issues = validate_flashback_spans(ir)
    fb_issues = [it for it in issues if it.get("code") == "FLASHBACK_PREMATURE_RETURN"]
    assert len(fb_issues) == 1
    assert fb_issues[0]["shot_index"] == 4
    assert "before_spaces" in fb_issues[0]
    assert set(fb_issues[0]["before_spaces"]) >= {"field_road", "bay", "boat"}

    packet = build_flashback_boundary_repair_packet(ir, fb_issues[0])
    assert packet is not None
    assert packet["allowed_end_shot_indices"] == [4]
    assert packet["return_shot_preview"]["index"] == 5
    assert packet["return_shot_preview"]["first_space"] == "boat"
    assert set(packet["before_spaces"]) >= {"field_road", "bay", "boat"}

    repaired = apply_flashback_boundary_repair(
        ir,
        timeline_id="yangxu_rise",
        b_end=3,
        response={"action": "extend_flashback", "end_shot_index": 4},
    )
    assert repaired is not None
    assert repaired["shots"][4]["timeline"] == "yangxu_rise"
    assert repaired["flashbacks"][0]["span"]["end_shot_index"] == 4
    _preflight_flashback_structure(repaired)


def test_phase3e_return_shot_preview_included_and_abstain_rejected():
    """WP8 Attempt 1 isomorphic: bay -> bay -> yangxu_rise -> estate_gate(omitted) -> bay."""
    from step01_v2.authoring import FLASHBACK_BOUNDARY_REPAIR_PROMPT
    from step01_v2.compiler import validate_flashback_spans
    from step01_v2.production import (
        apply_flashback_boundary_repair,
        build_flashback_boundary_repair_packet,
    )

    assert "return_shot_preview" in FLASHBACK_BOUNDARY_REPAIR_PROMPT
    assert "before_spaces" in FLASHBACK_BOUNDARY_REPAIR_PROMPT

    ir = {
        "spaces": [
            {"id": "bay", "kind": "area", "regions": [{"id": "water"}]},
            {"id": "study", "kind": "area", "regions": [{"id": "desk"}]},
            {"id": "academy", "kind": "area", "regions": [{"id": "gate"}]},
            {"id": "estate_gate", "kind": "area", "regions": [{"id": "front"}]},
        ],
        "actors": [{"id": "a1", "name": "人物甲"}],
        "props": [],
        "initial": {"actors": {"a1": {"space_id": "bay", "region_id": "water"}}, "props": {}},
        "flashbacks": [
            {
                "id": "yangxu_rise",
                "initial": {"actors": {"a1": {"space_id": "study", "region_id": "desk"}}, "props": {}},
                "span": {"start_shot_index": 2, "end_shot_index": 3, "return_timeline": "present", "required_actor_ids": ["a1"]},
            }
        ],
        "shots": [
            _phase3e_shot("bay", include_key=False, visual_note="水湾开场"),
            _phase3e_shot("bay", include_key=False, visual_note="老农避开"),
            _phase3e_shot("study", "yangxu_rise", visual_note="接手账册"),
            _phase3e_shot("academy", "yangxu_rise", visual_note="府学题名"),
            _phase3e_shot("estate_gate", include_key=False, visual_note="府门回绝"),
            _phase3e_shot("bay", include_key=False, visual_note="重回水湾小舟"),
        ],
    }

    fb_issues = [it for it in validate_flashback_spans(ir) if it.get("code") == "FLASHBACK_PREMATURE_RETURN"]
    assert len(fb_issues) == 1
    packet = build_flashback_boundary_repair_packet(ir, fb_issues[0])
    assert packet is not None
    assert packet["allowed_end_shot_indices"] == [4]
    assert packet["return_shot_preview"]["index"] == 5
    assert packet["return_shot_preview"]["first_space"] == "bay"
    assert apply_flashback_boundary_repair(ir, timeline_id="yangxu_rise", b_end=3, response={"abstain": True}) is None
    repaired = apply_flashback_boundary_repair(
        ir,
        timeline_id="yangxu_rise",
        b_end=3,
        response={"action": "extend_flashback", "end_shot_index": 4},
    )
    assert repaired is not None
    assert repaired["shots"][4]["timeline"] == "yangxu_rise"


def test_phase3e_negative_guards_unlinked_explicit_and_out_of_bounds():
    from step01_v2.compiler import validate_flashback_spans
    from step01_v2.production import (
        apply_flashback_boundary_repair,
        build_flashback_boundary_repair_packet,
    )

    def _mk_ir(shot4_tl, shot4_include_key: bool, shot5_space: str, shot5_tl=None, shot5_include_key: bool = False):
        return {
            "spaces": [
                {"id": "bay", "kind": "area", "regions": [{"id": "water"}]},
                {"id": "study", "kind": "area", "regions": [{"id": "desk"}]},
                {"id": "estate_gate", "kind": "area", "regions": [{"id": "front"}]},
                {"id": "shop", "kind": "area", "regions": [{"id": "hall"}]},
            ],
            "actors": [{"id": "a1", "name": "人物甲"}],
            "props": [],
            "initial": {"actors": {"a1": {"space_id": "bay", "region_id": "water"}}, "props": {}},
            "flashbacks": [
                {
                    "id": "yangxu_rise",
                    "initial": {"actors": {"a1": {"space_id": "study", "region_id": "desk"}}, "props": {}},
                    "span": {"start_shot_index": 2, "end_shot_index": 3, "return_timeline": "present", "required_actor_ids": ["a1"]},
                }
            ],
            "shots": [
                _phase3e_shot("bay", include_key=False),
                _phase3e_shot("bay", include_key=False),
                _phase3e_shot("study", "yangxu_rise"),
                _phase3e_shot("study", "yangxu_rise"),
                _phase3e_shot("estate_gate", shot4_tl, include_key=shot4_include_key),
                _phase3e_shot(shot5_space, shot5_tl, include_key=shot5_include_key),
            ],
        }

    # (a) shots[5] is an unseen space (shop) explicitly in present -> must NOT offer packet
    ir_unseen = _mk_ir(None, False, "shop", "present", True)
    iss_unseen = [it for it in validate_flashback_spans(ir_unseen) if it.get("code") == "FLASHBACK_PREMATURE_RETURN"]
    assert len(iss_unseen) == 1
    assert build_flashback_boundary_repair_packet(ir_unseen, iss_unseen[0]) is None

    # (b) shots[4] explicitly declares "present" -> must NOT offer packet or overwrite
    ir_explicit = _mk_ir("present", True, "bay")
    iss_explicit = [it for it in validate_flashback_spans(ir_explicit) if it.get("code") == "FLASHBACK_PREMATURE_RETURN"]
    assert len(iss_explicit) == 1
    assert build_flashback_boundary_repair_packet(ir_explicit, iss_explicit[0]) is None
    assert ir_explicit["shots"][4]["timeline"] == "present"

    # (c) model attempts end_shot_index = 5 (touching return_shot_preview) -> must reject
    ir_valid = _mk_ir(None, False, "bay")
    assert apply_flashback_boundary_repair(
        ir_valid,
        timeline_id="yangxu_rise",
        b_end=3,
        response={"action": "extend_flashback", "end_shot_index": 5},
    ) is None


def test_preflight_whole_voice_order_adjacent_spans_and_mouth_conflicts():
    from step01_v2.chapter import voice_assignment_issues

    voices = {"D1": {"delivery": "spoken", "speaker_name": "甲", "text": "来了。走了。",
                     "legal_split_spans": [[0, 3], [3, 6]]}}
    ir = {"actors": [{"id": "a", "name": "甲"}, {"id": "b", "name": "乙"}],
          "shots": [{"speech": [{"voice_ref": "D1", "text_span": piece, "start_ms": 0, "end_ms": 3000}]}
                    for piece in [[0, 3], [3, 6]]]}
    assert not voice_assignment_issues(ir, voices)
    assert {p["code"] for p in voice_assignment_issues({**ir, "shots": ir["shots"][:1]}, voices)} == {
        "SPEECH_TEXT_GAP", "SPEECH_SPLIT_MISMATCH",
    }
    assert voice_assignment_issues({**ir, "shots": ir["shots"][::-1]}, voices)
    assert voice_assignment_issues({**ir, "shots": [ir["shots"][0], {}, ir["shots"][1]]}, voices)
    for shot in ir["shots"]:
        shot["mouth_blocks"] = [{"actor_id": "b", "start_ms": 0, "end_ms": 3000},
                                {"actor_id": "a", "start_ms": 3000, "end_ms": 4000}]
    assert not voice_assignment_issues(ir, voices)
    for shot in ir["shots"]:
        shot["mouth_blocks"][0]["actor_id"] = "a"
    assert [i["code"] for i in voice_assignment_issues(ir, voices)] == ["speech_mouth_conflict"] * 2


def test_sample_and_return_boundary_before_spending():
    from step01_v2 import production as prod
    from step01_v2.compiler import present_spaces_before_flashback

    shots = [_make_flashback_shot(i, space, lane, include_key=lane is not None)
             for i, (space, lane) in enumerate([("hall", "present"), ("room", "past"),
                                                ("yard", None), ("annex", "present")])]
    shots[0]["frames"]["samples"] = [{"framing": {"space_id": "dock",
                                                 "additional_views": [{"space_id": "annex"}]}}]
    source = {"shots": shots, "flashbacks": [{"id": "past"}]}
    assert present_spaces_before_flashback(source, 1) == ["hall", "dock", "annex"]
    issue = prod.validate_flashback_spans(source)[0]
    assert prod.build_flashback_boundary_repair_packet(source, issue)["allowed_end_shot_indices"] == [2]
    shots[3]["frames"]["first"]["events"] = [{"op": "enter", "actor_id": "a"}]
    assert prod.build_flashback_boundary_repair_packet(source, issue) is None
    assert prod.apply_flashback_boundary_repair(source, timeline_id="past", b_end=1,
            response={"action": "extend_flashback", "end_shot_index": 2}) is None


def test_pipeline_rejects_voice_and_state_loss_without_patch(tmp_path, monkeypatch):
    from step01_v2 import production as prod

    monkeypatch.setattr("step01_script_gen.orchestrator.outline_structure.plan_acceptance_problems",
                        lambda *a, **kw: [])
    ir, plan = _director2()
    first = deepcopy(ir)
    first["shots"][0]["speech"] = []
    second = deepcopy(ir)
    for shot in second["shots"]:
        for frame in (shot["frames"]["first"], shot["frames"]["last"]):
            frame["events"] = []
    attempts = []

    def author(**kwargs):
        attempts.append(kwargs)
        return deepcopy(first if len(attempts) == 1 else second)

    with pytest.raises(SpatialIrError) as err:
        prod.run_v2_chapter_pipeline(identity=ir["identity"], novel_text="原文", chapter_dir=tmp_path,
            plan=plan, author_fn=author, author_retries=1, compile_patch_fn=lambda *_: pytest.fail("patch"),
            commit_fn=lambda *args, **kw: pytest.fail("commit"), verify_next_handoff=False)
    assert "SPEECH_TEXT_UNCOVERED" in attempts[1]["retry_feedback"]
    assert err.value.code == "RETRY_STATE_REGRESSION"
    assert err.value.call_counters["compile_patch_calls"] == 0


def test_pipeline_rejects_unbound_vehicle_before_spending(tmp_path, monkeypatch):
    from step01_v2 import production as prod

    monkeypatch.setattr("step01_script_gen.orchestrator.outline_structure.plan_acceptance_problems",
                        lambda *a, **kw: [])
    ir, plan = _director2()
    ir["spaces"][0]["kind"] = "vehicle"
    ir["spaces"][0].pop("scene_object", None)
    with pytest.raises(SpatialIrError) as err:
        prod.run_v2_chapter_pipeline(
            identity=ir["identity"], novel_text="原文", chapter_dir=tmp_path, plan=plan,
            author_fn=lambda **kw: ir, author_retries=0, compile_patch_fn=lambda *_: pytest.fail("patch"),
            commit_fn=lambda *args, **kw: pytest.fail("commit"), verify_next_handoff=False)
    assert err.value.path == "spaces[0].scene_object"
    assert err.value.call_counters["compile_patch_calls"] == 0


@pytest.mark.parametrize("mutation", ["replace", "rename", "resize", "region", "extend"])
def test_inherited_vehicle_binding(monkeypatch, mutation):
    from step01_v2 import handoff
    from tests.step01_v2.test_chapter import _moving_vehicle_trial

    source, plan = _moving_vehicle_trial()
    _, ledger = handoff._compile(source, plan)
    actors, props, vehicles = handoff._terminal_state(ledger)
    bound = {
        "source_binding": dict(source["identity"], script_revision="prior"),
        "actors": {k: dict(name=ledger.actors[k]["name"], location=v) for k, v in actors.items()},
        "props": {k: dict(label=ledger.props[k]["label"], **v) for k, v in props.items()},
        "vehicle_locations": vehicles,
    }
    monkeypatch.setattr(handoff, "build_bound_handoff", lambda *args: bound)
    contract = handoff.native_opening_contract(bound, source)
    following = deepcopy(source)
    following["identity"]["chapter_index"] += 1
    following["initial"] = deepcopy(contract["initial"])
    following["shots"][0]["frames"]["last"]["events"][-1]["to"]["region_id"] = "bench"
    vehicle = following["scene_objects"][0]
    cabin = following["spaces"][-1]
    if mutation == "replace":
        following["scene_objects"].append(dict(vehicle, id="other", name="押运货车"))
        cabin["scene_object"] = "other"
    elif mutation == "rename":
        vehicle["name"] = "押运货车"
    elif mutation == "resize":
        vehicle["width_m"] = 2.1
    elif mutation == "region":
        cabin["regions"].clear()
    else:
        following["spaces"].reverse()
        cabin["regions"].append({"id": "front"})
        following["scene_objects"].append(dict(vehicle, id="other", name="押运货车"))
    args = dict(prior_source=source, prior_plan=plan, prior_dir="chapter_001")
    issues = handoff.native_opening_issues(following, contract)
    if mutation == "extend":
        assert not issues
        assert handoff.verify_next_initial(following, bound, **args) == "prior"
        compiled, _ = handoff._compile(following, plan)
        assert "小客车" in compiled["scene_objects"]
    else:
        assert issues and all(i["code"] == "HANDOFF_STATE_MISMATCH" for i in issues)
        with pytest.raises(SpatialIrError) as exc:
            handoff.verify_next_initial(following, bound, **args)
        assert exc.value.code == "HANDOFF_STATE_MISMATCH"


def test_native_opening_preserves_absent_and_placed_entities_and_vehicle():
    from step01_v2.handoff import native_opening_contract, native_opening_issues

    shore = {"space_id": "yard", "region_id": "gate"}
    previous = {"spaces": [{"id": "van", "scene_object": "car"}, {"id": "yard"}, {"id": "old"}],
                "scene_objects": [{"id": "car"}, {"id": "shed"}]}
    bound = {"actors": {"away": {"name": "客人", "location": {"state": "absent"}},
                        "driver": {"name": "司机", "location": {"space_id": "van", "region_id": "seat"}}},
             "props": {"bag": {"label": "行李", "state": "placed", "location": shore}},
             "vehicle_locations": {"van": shore}}
    original = deepcopy(bound)
    required = native_opening_contract(bound, previous)
    assert [r["id"] for r in required["spaces"]] == ["van", "yard"]
    assert required["scene_objects"] == [{"id": "car"}]
    good = deepcopy(required)
    good["actors"].append({"id": "new", "name": "店员"})
    good["initial"]["actors"]["new"] = deepcopy(shore)
    assert not native_opening_issues(good, required)
    bad = deepcopy(good)
    bad["actors"][0]["name"] = "来人"
    bad["initial"]["actors"]["driver"] = shore
    bad["initial"]["props"].clear()
    bad["initial"].pop("vehicle_locations")
    issues = native_opening_issues(bad, required)
    assert {i["path"] for i in issues} == {
        "initial.actors.away", "initial.actors.driver", "initial.props.bag", "initial.vehicle_locations.van"}
    assert {i["code"] for i in issues} == {"HANDOFF_STATE_MISMATCH"}
    required["initial"]["actors"]["away"].clear()
    assert bound == original


@pytest.mark.parametrize("two_stage", [False, True])
def test_native_opening_rejected_before_local_repairs(tmp_path, monkeypatch, two_stage):
    from step01_v2 import production as prod

    ir, plan = _director2()
    handoff = {"actors": {"absent": {"name": "前章访客", "location": {"state": "absent"}}}, "props": {}}
    prior = {"mode": "v2", "handoff": handoff, "prior_source": ir, "prior_handoff_revision": "previous"}
    monkeypatch.setattr(prod, "load_prior_handoff_context", lambda *a, **kw: prior)
    monkeypatch.setattr("step01_script_gen.orchestrator.outline_structure.plan_acceptance_problems",
                        lambda *a, **kw: [])

    def author(**kw):
        assert kw["chapter_context"]["native_opening"]["initial"]["actors"]["absent"] == {"state": "absent"}
        kw["chapter_context"]["native_opening"].clear()
        return deepcopy(ir)

    def forbidden(*a, **kw):
        pytest.fail("unexpected downstream callback")

    with pytest.raises(SpatialIrError) as caught:
        run_v2_chapter_pipeline(identity=ir["identity"], novel_text="原文", chapter_dir=tmp_path / "out",
            prior_dir=tmp_path, chapter_context={}, plan=plan, author_fn=author, author_retries=0,
            author_skeleton_fn=author, author_details_fn=forbidden, two_stage_author=two_stage,
            compile_patch_fn=forbidden, commit_fn=forbidden, verify_next_handoff=False)
    assert caught.value.code == ("SKELETON_INVALID" if two_stage else "HANDOFF_STATE_MISMATCH")
    assert "initial.actors.absent" in (str(caught.value) if two_stage else caught.value.path)
    assert caught.value.call_counters["compile_patch_calls"] == 0

def test_motion_clock_normalization_is_exact_and_preserves_authored_timing():
    from step01_v2.production import _normalize_authored_ir_defaults

    segments = [
        {"motion": "0至1.5秒，甲停步。", "end_ms": 1500},
        {"motion": "1.5-3秒：1.5至3秒，抬眼。", "end_ms": 3000},
        {"motion": "3-4秒内保持姿势", "end_ms": 4000},
        {"motion": "4至6秒，时间不符", "end_ms": 5000},
        {"motion": "5至6秒，", "end_ms": 6000},
        {"motion": "镜头记录6至7秒，保留正文", "end_ms": 7000},
        {"motion": "7-8，数字不是时间", "end_ms": 8000},
    ]
    original = {"shots": [{"segments": segments}]}
    before = deepcopy(original)
    result = _normalize_authored_ir_defaults(original)
    assert original == before and result == _normalize_authored_ir_defaults(result)
    rows = result["shots"][0]["segments"]
    assert [r["motion"] for r in rows[:2]] == ["甲停步。", "抬眼。"]
    assert [r["end_ms"] for r in rows] == [r["end_ms"] for r in segments]
    assert rows[2:] == segments[2:]


def test_audit_patch_cannot_reintroduce_matching_clock_or_claim_a_noop():
    from step01_v2.repair import _apply

    ir, _ = _director2()
    original = deepcopy(ir)
    allowed = {("shots", 0, "segments", 0, "motion")}

    def patch_motion(motion):
        response = {"operations": [{"path": "shots[0].segments[0].motion", "value": "0至3秒，" + motion}]}
        return _apply(ir, response, allowed, set(), {})

    assert patch_motion("微微抬头。")["shots"][0]["segments"][0]["motion"] == "微微抬头。"
    with pytest.raises(ValueError, match="No IR changes"):
        patch_motion(ir["shots"][0]["segments"][0]["motion"])
    assert ir == original


def test_best_guard_counts_only_hard_lifecycle_findings(tmp_path):
    from step01_v2.chapter import compile_chapter
    from step01_v2.production import build_candidate_package

    ir, plan = _director2()
    novel = "值班员甲问：“封条还在吗？”技术员丙答：“在。”"
    baseline = build_candidate_package(
        novel_text=novel, plan=plan, script=compile_chapter(ir, plan), director_ir=ir,
    )
    findings = [
        {"code": "LIFECYCLE_DECEASED_RESURRECTED", "severity": "hard"},
        {"code": "LIFECYCLE_INVALID_CORPSE_MOVE", "severity": "hard"},
        {"code": "LIFECYCLE_INVALID_CORPSE_MOVE", "severity": "advisory"},
    ]
    with patch("step01_v2.production.check_compiled_preaudit_readiness", return_value=findings):
        result = run_v2_chapter_pipeline(
            identity=ir["identity"], novel_text=novel, plan=plan, chapter_dir=tmp_path,
            baseline_package=baseline, author_fn=lambda **kw: ir,
            compile_patch_fn=pytest.fail, audit_patch_fn=pytest.fail, commit_fn=pytest.fail,
            verify_next_handoff=False,
        )
    assert result["summary"]["best_guard_winner"] == "baseline"
    assert result["summary"]["candidate_rank"] == (0, 2, 0, 2)


def test_invalid_corpse_move_routes_to_state_event():
    from step01_v2.repair import route_issue_responsibility

    for prefix in ("", "model_audit_"):
        route = route_issue_responsibility({"code": prefix + "LIFECYCLE_INVALID_CORPSE_MOVE"})
        assert route["known"] and route["layer"] == "state_event"
        assert "remove_invalid_corpse_move" in route["allowed_actions"]
