"""Real-output regression: a generated vehicle sequence cannot choose legacy silently."""
from __future__ import annotations

import copy
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

from step01_script_gen.constraints.world_state import (
    blocking_generated_world_state_findings,
    requires_generated_world_state,
)


def _shot(index, *, rid="skiff_1", kind="小舟"):
    row = {"name": "甲", "on_screen": True, "presence": "present",
           "support": {"id": rid, "kind": kind, "region_id": "deck"}}
    coverage = {"coverage": "full", "space_id": rid, "included_regions": ["deck"]}
    return {
        "index": index,
        "frame_layouts": {"ff": [copy.deepcopy(row)], "lf": [copy.deepcopy(row)]},
        "frame_coverage": {"ff": dict(coverage), "lf": dict(coverage)},
        "frame_assets": {"ff": [rid], "lf": [rid]},
        "frame_prop_states": {"ff": [], "lf": []},
    }


def _script():
    first = _shot(1)
    next_shot = _shot(2)
    next_shot["spatial_continuity"] = {"mode": "continuous", "prev_shot": 1}
    return {
        "spatial_contract": {"version": 1, "spaces": [
            {"id": "skiff_1", "name": "通行设备", "kind": "vehicle",
             "regions": [{"id": "deck", "name": "平台"}]},
        ]},
        "shots": [first, next_shot],
    }


def _codes(script):
    return {row["code"] for row in blocking_generated_world_state_findings(script)}


def _absent_edge_scene():
    doc = _script()
    left, right = doc["shots"]
    for shot in (left, right):
        shot.update(scene="检修间", location="前舱", ff_desc="操作员就位", lf_desc="操作员观察仪表")
    del right["spatial_continuity"]
    for rows in right["frame_layouts"].values():
        rows[0]["name"] = "乙"
    return doc


def test_neutral_missing_edge_uses_local_occupancy_and_preserves_frame_contract():
    from shared.frame_world_projection import build_step02a_spatial_context
    from shared.image_qc_parts.contract_and_sidecar import frame_qc_contract_digest
    from shared.vimax_bridge import compose_frame_prompt
    from step01_script_gen.constraints import world_state as ws
    from step01_script_gen.orchestrator import regen, scoring

    script = _absent_edge_scene()
    snapshot = copy.deepcopy(script)
    shot = script["shots"][1]
    linked = copy.deepcopy(script)
    linked["shots"][1]["spatial_continuity"] = {"mode": "continuous", "prev_shot": 1}
    old, new = (build_step02a_spatial_context(doc) for doc in (linked, script))
    assert "甲" in old["world_state_shots"]["2"]["ff"]["people"]
    assert new["world_state_shots"]["2"]["ff"]["people"] == {"乙": ("skiff_1", "deck")}
    records = ws.replay_world_state(script)["findings"]
    assert {r["code"] for r in records} == {
        "world_generation_edge_missing", "world_continuity_link_missing", "world_visible_person_missing"}
    assert len(records) == 4 and all(r["severity"] == "advisory" and not r["repairable"] for r in records)
    assert not _codes(script)
    assert not regen._regen_world_state_problem(script, script)
    quality = scoring._build_step01_quality_gate(copy.deepcopy(script), "")
    assert {r["code"] for r in records} <= {r["code"] for r in quality["advisory"]}
    for frame in ("first_frame", "last_frame"):
        assert compose_frame_prompt(shot, [], frame, spatial_context=old) == (
            compose_frame_prompt(shot, [], frame, spatial_context=new))
        assert frame_qc_contract_digest(shot, frame, spatial_context=old) == (
            frame_qc_contract_digest(shot, frame, spatial_context=new))
    assert script == snapshot


def test_neutral_missing_edge_reaches_cp2_without_repair(tmp_path, monkeypatch):
    from shared import step01_checkpoint
    from step01_script_gen.orchestrator import commit, local_contract_repair, runtime

    script = _absent_edge_scene()
    monkeypatch.setattr(runtime, "CHAPTER_DIR", tmp_path)
    monkeypatch.setattr(runtime, "OUTPUT_FILE", tmp_path / "script_result.json")
    monkeypatch.setattr(local_contract_repair, "recover", lambda *a, **kw: pytest.fail("unexpected repair"))

    class ReachedCP2(BaseException):
        pass

    def checkpoint(_store, stage, **_):
        assert stage == step01_checkpoint.CP2_CANDIDATE_GENERATED
        raise ReachedCP2

    monkeypatch.setattr(step01_checkpoint, "write", checkpoint)
    with pytest.raises(ReachedCP2):
        commit._commit_step01_outputs(script, "", require_world_state=True)


@pytest.mark.parametrize("edge", [{}, {"mode": "continuous", "prev_shot": 0}, {"mode": "reset"}])
def test_authored_invalid_edge_still_blocks(edge):
    script = _absent_edge_scene()
    script["shots"][1]["spatial_continuity"] = edge
    assert _codes(script) == {"world_generation_edge_missing"}


def test_unregistered_transition_endpoint_blocks_even_without_a_link():
    from step01_script_gen.constraints.world_state import spatial_binding_findings

    script = _absent_edge_scene()
    script["shots"][1]["frame_layouts"]["ff"][0].pop("support")
    script["shots"][1]["spatial_transitions"] = [
        {"name": "乙", "start": "ff", "end": "lf", "from": "未登记",
         "to": "skiff_1:deck", "event": "乙进入作业区"},
    ]
    assert not _codes(script)
    assert {r["code"] for r in spatial_binding_findings(script)} == {"spatial_transition_endpoint_unknown"}


def test_missing_edge_neither_blocks_nor_inherits_an_unconfirmed_hold():
    from shared.frame_world_projection import build_step02a_spatial_context, frame_world_props, visible_world_holds
    from step01_script_gen.constraints.world_state import replay_world_state

    script = _absent_edge_scene()
    shot = script["shots"][1]
    for rows in shot["frame_layouts"].values():
        rows[0]["name"] = "甲"
    script["props"] = [{"id": "token", "name": "铜环"}]
    script["shots"][0]["frame_prop_states"]["lf"] = [
        {"id": "token", "state": "held", "holder": "甲", "appearance": "铜环"},
    ]
    assert not _codes(script)
    assert any(r["code"] == "world_continuity_link_missing" and r["severity"] == "advisory"
               for r in replay_world_state(script)["findings"])
    ctx = build_step02a_spatial_context(script)
    assert visible_world_holds(shot, "first_frame", None, frame_world_props(shot, "ff", ctx)) == []
    shot["spatial_continuity"] = {"mode": "continuous", "prev_shot": 1}
    ctx = build_step02a_spatial_context(script)
    assert visible_world_holds(shot, "first_frame", None, frame_world_props(shot, "ff", ctx)) == ["铜环"]


def test_guessed_cuts_do_not_create_a_state_chain():
    from step01_script_gen.constraints.world_state import replay_world_state

    script = _absent_edge_scene()
    third = copy.deepcopy(script["shots"][1])
    third["index"] = 3
    script["shots"].append(third)
    assert not _codes(script)
    rows = replay_world_state(script)["findings"]
    assert {(r["shot_id"], r["frame_id"], r["severity"]) for r in rows
            if r["code"] == "world_visible_person_missing"} == {
               (2, frame, "advisory") for frame in ("ff", "lf")}



def test_missing_person_from_explicit_chain_or_local_ledger_cannot_be_hidden():
    from step01_script_gen.constraints.world_state import replay_world_state

    script = _absent_edge_scene()
    left, middle = script["shots"]
    final = copy.deepcopy(middle)
    final.update(index=3, spatial_continuity={"mode": "continuous", "prev_shot": 2})
    script["shots"].append(final)
    assert not _codes(script)
    records = replay_world_state(script)["findings"]
    assert not [r for r in records if r["code"] == "world_visible_person_missing" and r["severity"] == "hard"]
    middle["spatial_continuity"] = {"mode": "continuous", "prev_shot": 1}
    records = replay_world_state(script)["findings"]
    assert {(r["shot_id"], r["frame_id"], r["entity_id"]) for r in records
            if r["code"] == "world_visible_person_missing" and r["severity"] == "hard"} == {
               (n, fid, "甲") for n in (2, 3) for fid in ("ff", "lf")}
    del middle["spatial_continuity"]
    middle["frame_layouts"]["ff"] += copy.deepcopy(left["frame_layouts"]["ff"])
    script["shots"].pop()
    records = replay_world_state(script)["findings"]
    assert not _codes(script)
    assert {(r["shot_id"], r["frame_id"], r["entity_id"]) for r in records
            if r["code"] == "world_visible_person_missing" and r["severity"] == "hard"} == {(2, "lf", "甲")}


def test_old_internally_consistent_visual_plan_rejects_changed_occupancy(monkeypatch):
    from step01_script_gen.constraints import world_state as ws
    from step02a_frame_gen.execution_plan import build_visual_plan, verify_plan_changes
    from shared.quality_gate import ensure_script_revision

    monkeypatch.setenv("VIDEO_MEDIA_POLICY", "first_last")
    script = _absent_edge_scene()
    for shot in script["shots"]:
        shot.update(duration=5.0, duration_sec=5.0, motion_desc="站在原处观察仪表")
    scope = {"book_index": 1, "book_name": "fixture", "chapter": 1}
    script.update(book_index=1, book_name="fixture", chapter_index=1)
    ensure_script_revision(script)
    replay = ws.replay_world_state

    def old_fallback(doc, **kwargs):
        result = replay(doc, **kwargs)
        result["shots"]["2"]["ff"]["people"]["甲"] = ("skiff_1", "deck")
        return result

    with monkeypatch.context() as old:
        old.setattr(ws, "replay_world_state", old_fallback)
        old_plan = build_visual_plan(script, scope=scope)
    new = build_visual_plan(script, scope=scope)
    assert new["source"] == old_plan["source"]
    assert new["spatial_context"]["world_state_digest"] != old_plan["spatial_context"]["world_state_digest"]
    assert not verify_plan_changes(new, script)
    assert [r["code"] for r in verify_plan_changes(old_plan, script)] == ["plan_world_state_drift"]


def test_fresh_repeat_without_v1_blocks_instead_of_legacy_replay():
    script = _script()
    script.pop("spatial_contract")
    for shot in script["shots"]:
        for field in ("frame_coverage", "frame_assets", "frame_prop_states", "spatial_continuity"):
            shot.pop(field, None)
    assert requires_generated_world_state(script)
    assert _codes(script) == {"world_generation_contract_missing"}


def test_nonrecurring_or_ground_layouts_do_not_opt_in():
    assert not requires_generated_world_state({"shots": [_shot(1), _shot(2, rid="other")]})
    assert not requires_generated_world_state({"shots": [
        _shot(1, kind="湾堤"), _shot(2, kind="湾堤"), None, "bad",
    ]})


def test_typed_needs_actual_buckets_but_explicit_empty_is_allowed():
    script = _script()
    assert not _codes(script)
    # View obscured or not established: empty asset list is legitimate here.
    one = script["shots"][1]
    one["frame_coverage"]["ff"] = {"coverage": "unknown"}
    one["frame_assets"]["ff"] = []
    assert not _codes(script)
    del one["frame_coverage"]["lf"]
    del one["frame_assets"]["lf"]
    one["frame_prop_states"]["lf"] = [{}]
    assert _codes(script) == {
        "world_generation_coverage_missing", "world_generation_assets_missing",
        "world_generation_props_missing",
    }


def test_disconnected_valid_index_cannot_fake_carry():
    script = _script()
    unrelated = {"index": 2}
    script["shots"][1]["index"] = 3
    script["shots"].insert(1, unrelated)
    script["shots"][2]["spatial_continuity"]["prev_shot"] = 2
    assert _codes(script) == {"world_generation_edge_missing"}
    unrelated["spatial_continuity"] = {"mode": "continuous", "prev_shot": 1}
    assert not _codes(script)
    script["shots"][2]["spatial_continuity"] = {"mode": "reset", "basis": "次日时间跳跃"}
    assert not _codes(script)


def test_incomplete_registration_cannot_be_hidden_by_typed_shell():
    script = _script()
    script["spatial_contract"]["spaces"] = []
    assert "world_generation_space_missing" in _codes(script)
    script["shots"] = []
    assert _codes(script) == {"world_generation_contract_missing"}


def test_commit_blocks_fresh_candidate_before_checkpoint_or_audit(tmp_path, monkeypatch):
    from shared import step01_checkpoint
    from step01_script_gen.orchestrator import commit, final_audit, runtime

    def unexpected(*_args, **_kwargs):
        raise AssertionError("incomplete world contract reached checkpoint or audit")

    monkeypatch.setattr(runtime, "CHAPTER_DIR", tmp_path)
    old_script = tmp_path / "script_result.json"
    old_script.write_text('{"keep": true}', encoding="utf-8")
    monkeypatch.setattr(runtime, "OUTPUT_FILE", old_script)
    monkeypatch.setattr(step01_checkpoint, "write", unexpected)
    monkeypatch.setattr(final_audit, "_final_audit_focus", unexpected)
    fresh = _script()
    fresh.pop("spatial_contract")
    snapshot = copy.deepcopy(fresh)
    _, report = commit._commit_step01_outputs(fresh, "", require_world_state=True)
    assert fresh == snapshot
    manifest = json.loads((tmp_path / "step01_commit.json").read_text(encoding="utf-8"))
    assert report["status"] == manifest["status"] == "BLOCK"
    assert manifest["blocking"][0]["code"] == "world_generation_contract_missing"
    assert old_script.read_text(encoding="utf-8") == '{"keep": true}'
    assert not (tmp_path / "step01_audit.json").exists()


def test_registered_empty_vehicle_and_id_only_support_require_typed_state():
    for empty in (True, False):
        script = _script()
        script["spatial_contract"]["spaces"][0].update(name="甲号", scene_object="A")
        script["scene_objects"] = {"A": {"category": "载具"}}
        for shot in script["shots"]:
            for fid in ("ff", "lf"):
                if empty:
                    shot["frame_layouts"][fid] = []
                else:
                    shot["frame_layouts"][fid][0]["support"].pop("kind")
                    shot["frame_assets"][fid] = []
                del shot["frame_prop_states"][fid]
                del shot["frame_coverage"][fid]
        assert requires_generated_world_state(script)
        assert _codes(script) == {"world_generation_coverage_missing",
                                  "world_generation_props_missing"}


def test_absent_subject_and_unshown_registered_vehicle_do_not_opt_in():
    script = _script()
    for shot in script["shots"]:
        for fid in ("ff", "lf"):
            shot["frame_layouts"][fid][0]["presence"] = "absent"
            shot["frame_layouts"][fid][0]["on_screen"] = False
            shot["frame_assets"][fid] = []
            shot["frame_coverage"][fid] = {"coverage": "unknown"}
    assert not requires_generated_world_state(script)


def test_cached_typed_empty_vehicle_still_blocks_incomplete_buckets(tmp_path, monkeypatch):
    from shared import step01_checkpoint
    from step01_script_gen.orchestrator import commit, runtime

    def unexpected(*_args, **_kwargs):
        raise AssertionError("incomplete typed draft reached checkpoint")

    monkeypatch.setattr(runtime, "CHAPTER_DIR", tmp_path)
    monkeypatch.setattr(step01_checkpoint, "write", unexpected)
    script = _script()
    for shot in script["shots"]:
        shot["frame_layouts"] = {"ff": [], "lf": []}
        shot.pop("frame_prop_states")
    _, report = commit._commit_step01_outputs(script, "")
    assert report["status"] == "BLOCK"
    assert report["blocking"][0]["code"] == "world_generation_props_missing"

# Exercise the actual parse, trigger, adoption and rollback; only the reply is scripted.
def _regen_example(*, climax_count=3, durations=(6, 6, 6, 6)):
    script = _script()
    script.update(title="设备演练", characters=[], meta={"climax_keywords": ["总闸落下"]})
    script["shots"] = [_shot(i, kind="检修车") for i in range(1, 5)]
    for i, (row, seconds) in enumerate(zip(script["shots"], durations), 1):
        action = "总闸落下" if i <= climax_count else "记录读数"
        row.update(main_subject="巡检员", duration_sec=seconds, duration=seconds,
                   location="检修区", prompt="中景，巡检员查看表盘",
                   ff_desc="巡检员面朝表盘", lf_desc="巡检员查看数值",
                   motion_desc=f"0-{seconds}秒：{action}", narration_segment="继续演练",
                   subtitle="继续演练", keyframes=[])
        if i > 1:
            row["spatial_continuity"] = {"mode": "continuous", "prev_shot": i - 1}
    return script


def _drop_world(script, *, keep_support=False):
    script.pop("spatial_contract")
    for row in script["shots"]:
        for field in ("frame_assets", "frame_coverage", "frame_prop_states", "spatial_continuity"):
            row.pop(field, None)
        if not keep_support:
            row["frame_layouts"] = {"ff": [], "lf": []}


def _main_gap(monkeypatch, tmp_path, first, novel, seen, *, plan=None):
    """Stop at the next native phase, after GAP has chosen a whole draft."""
    from shared import chapter_reader
    from step01_script_gen import concurrent_extract, main
    from step01_script_gen.orchestrator import generation, regen, runtime

    class AfterGap(Exception):
        pass

    def next_phase(script, *_args, **_kwargs):
        seen["chosen"] = script
        raise AfterGap

    class Bank:
        _data = {}

        def load(self):
            pass

        def clone_in_memory(self):
            return self

    for key, value in {
        "CHAPTER_DIR": tmp_path, "SCRIPT_FILE": tmp_path / "script_result.json",
        "NOVEL_CHAPTER": 1, "CharacterBank": Bank, "SceneObjectsBank": Bank,
        "OUTLINE_ENABLED": bool(plan), "CHARACTER_EXTRACTION_ENABLED": False,
        "SCENE_OBJECT_EXTRACTION_ENABLED": False, "GAP_ANALYSIS_ENABLED": True,
        "GAP_MAX_REGEN_ATTEMPTS": 1, "SHOT_COUNT_REGEN_ENABLED": True,
        "_prompt_changed": lambda *a, **k: True, "_redirect_to_log": lambda: sys.stdout,
        "_action_budget_admission": lambda *a, **k: {"allowed": True},
        "_timing_dump": lambda *a, **k: None, "_metrics_dump": lambda *a, **k: None,
    }.items():
        monkeypatch.setattr(runtime, key, value)
    monkeypatch.setattr(runtime, "_runtime_path", lambda name: tmp_path / name)
    monkeypatch.setattr(runtime, "_REAL_STDOUT", sys.stdout)
    monkeypatch.setattr(sys, "argv", ["step01_script_gen.main"])
    monkeypatch.setenv("STEP01_ENGINE", "v1")
    monkeypatch.delenv("STEP01_EPISODE", raising=False)
    monkeypatch.setattr(generation, "read_chapter", lambda *a, **k: novel)
    def unexpected_read(*_args, **_kwargs):
        raise AssertionError("GAP report must not read or analyze the source again")

    monkeypatch.setattr(chapter_reader, "extract_section", unexpected_read)
    monkeypatch.setattr(chapter_reader, "_analyze_chapter_scenes", unexpected_read)
    monkeypatch.setattr(runtime, "print_gap_report", lambda report: seen.update(report=report))
    if plan:
        monkeypatch.setattr(
            concurrent_extract, "extract_all_concurrent",
            lambda *a, **k: {"outline": {"executable": True, "plan": plan}},
        )
    monkeypatch.setattr(generation, "_generate_script_candidates",
                        lambda *a, **k: [({"total": 100, "_model": "initial"}, first)])
    monkeypatch.setattr(regen, "_regen_over_limit", next_phase)

    def capture_producer(model):
        seen["producer"] = model

    monkeypatch.setattr(regen, "_complementary_repair_model", capture_producer)
    with pytest.raises(AfterGap):
        main.main()
    return seen["chosen"]


@pytest.mark.parametrize("route", ["gap", "duration", "structure"])
@pytest.mark.parametrize(
    ("case", "accept"),
    [
        ("clean", True),
        ("missing-frame", False),
        ("corrected", True),
        ("still-invalid", False),
        ("delete-v1", False),
        ("delete-trigger", False),
        ("newly-applicable", False),
        ("legacy", True),
        ("exception", False),
        ("content", False),
        ("locked-voice", False),
        ("renamed", True),
    ],
)
def test_whole_regeneration_reuses_world_admission(
    monkeypatch, tmp_path, route, case, accept,
):
    from shared import config
    from step01_script_gen.constraints import world_state
    from step01_script_gen.orchestrator import regen, runtime

    base_sec = (6, 6, 6, 6)
    new_sec = base_sec
    if route == "duration":
        base_sec = (10, 10, 10, 10)
        new_sec = (8, 8, 8, 8)
    elif route == "structure":
        base_sec = (2, 2, 6, 6)
        if case == "clean":
            new_sec = (2, 6, 6, 6)  # N→M path, not just N→0.
    old_raw = _regen_example(climax_count=0 if route == "gap" else 3, durations=base_sec)
    new_raw = _regen_example(durations=new_sec)
    new_raw["title"] = "重生候选"
    if case in ("corrected", "still-invalid"):
        for i in (0, 1):
            del old_raw["shots"][i]["frame_prop_states"]["ff"]
    if case in ("missing-frame", "still-invalid", "newly-applicable"):
        del new_raw["shots"][0]["frame_prop_states"]["ff"]
    if case in ("newly-applicable", "legacy"):
        _drop_world(old_raw)
    if case in ("legacy", "delete-v1", "delete-trigger"):
        contract = new_raw["spatial_contract"]
        _drop_world(new_raw, keep_support=case == "delete-v1")
        if case == "delete-trigger":
            new_raw["spatial_contract"] = contract
    if case == "renamed":
        rid = new_raw["spatial_contract"]["spaces"][0]["id"]
        new_raw = json.loads(json.dumps(new_raw).replace(f'"{rid}"', '"vehicle_alt"'))
    if case == "content" and route == "gap":
        # Zero-climax rescue still has to reject a jump of three or more shots.
        for i in range(5, 8):
            extra = copy.deepcopy(new_raw["shots"][-1])
            extra.update(index=i, spatial_continuity={"mode": "continuous", "prev_shot": i - 1})
            new_raw["shots"].append(extra)
    elif case == "content":
        for row in old_raw["shots"]:
            row["narration_segment"] = row["subtitle"] = "现在切换备用线路"
        for row in new_raw["shots"]:
            row["narration_segment"] = row["subtitle"] = "收到"
    novel = "巡检员查看表盘。总闸落下。现在切换备用线路。继续演练。收到。"
    first = runtime.parse_response(json.dumps(old_raw, ensure_ascii=False), novel_text=novel)
    plan = None
    if case == "locked-voice":
        from step01_script_gen.plan_feasibility import plan_identity

        plan = {"dialogue_lines": ["现在切换备用线路"]}
        first["chapter_outline"] = plan
        first["plan_id"] = plan_identity(plan)
        first["shots"][0].update(narration_segment=plan["dialogue_lines"][0],
                                 subtitle=plan["dialogue_lines"][0], plan_refs={"lines": [1]})
    before = copy.deepcopy(first)
    reply = json.dumps(new_raw, ensure_ascii=False)
    if case == "exception":
        def fail(_script):
            raise ValueError("injected checker failure")

        monkeypatch.setattr(world_state, "blocking_generated_world_state_findings", fail)
    monkeypatch.setattr(config, "SHOT_COUNT_MAX", 0)
    monkeypatch.setattr(runtime, "DURATION_MAX_SEC", 36.0)
    monkeypatch.setattr(runtime, "resolve_model_prompt_profile",
                        lambda *a, **k: (lambda *a, **k: "prompt", "system"))
    monkeypatch.setattr(runtime, "build_regen_feedback", lambda *a, **k: "")
    calls = []
    notes = []
    monkeypatch.setattr(runtime._logger, "warn", lambda msg: notes.append(str(msg)))

    def generate(request):
        calls.append(request.json_schema["name"])
        assert request.json_schema["name"] != "split_over_cap_shot"
        return SimpleNamespace(success=True, text=reply)

    monkeypatch.setattr(runtime, "create_service", lambda: SimpleNamespace(generate=generate))
    if route == "gap":
        seen = {}
        actual = _main_gap(monkeypatch, tmp_path, first, novel, seen, plan=plan)
        assert seen["producer"] == (None if accept else "initial")
    elif route == "duration":
        actual = regen._regen_over_limit(first, novel, max_attempts=1, plan=plan)
    else:
        actual = regen._regen_structural_over_limit(first, novel, max_attempts=1, plan=plan)

    assert len(calls) == 1
    assert (actual.get("title") == "重生候选") is accept, notes
    if case == "locked-voice":
        assert any("选用台词未逐字保住" in note for note in notes), notes
    elif not accept and case != "content":
        assert any("生成态世界状态" in note for note in notes), notes
    if not accept:
        assert actual is first
        assert actual == before

def test_duration_world_rejection_keeps_existing_count_truncation(monkeypatch):
    from shared import config
    from step01_script_gen.orchestrator import regen, runtime

    old_raw = _regen_example(durations=(10, 10, 10, 10))
    new_raw = _regen_example(durations=(7, 7, 7, 7))
    del new_raw["shots"][0]["frame_prop_states"]["ff"]
    new_raw["shots"].pop()

    def encode(script):
        return json.dumps(script, ensure_ascii=False)

    before = runtime.parse_response(encode(old_raw))
    monkeypatch.setattr(config, "SHOT_COUNT_MAX", 3)
    monkeypatch.setattr(runtime, "resolve_model_prompt_profile",
                        lambda *a, **k: (lambda *a, **k: "prompt", "system"))
    monkeypatch.setattr(runtime, "build_regen_feedback", lambda *a, **k: "")
    calls = []

    def generate(request):
        calls.append(request)
        return SimpleNamespace(success=True, text=encode(new_raw))

    monkeypatch.setattr(runtime, "create_service", lambda: SimpleNamespace(generate=generate))
    actual = regen._regen_over_limit(before, "", max_attempts=1)
    assert len(calls) == 1
    assert actual is before
    assert [row["index"] for row in actual["shots"]] == [1, 2, 3]
    assert regen._actual_shots_total(actual) == 30
    assert blocking_generated_world_state_findings(actual) == []


@pytest.mark.parametrize("novel", ["巡检员逐项读出备用线路。", ""])
def test_main_gap_report_passes_current_source_without_reader(monkeypatch, tmp_path, novel):
    from step01_script_gen.orchestrator import runtime

    first = _regen_example()
    seen = {}

    def no_regen():
        raise AssertionError("the passing first draft must not regenerate")

    monkeypatch.setattr(runtime, "create_service", no_regen)
    assert _main_gap(monkeypatch, tmp_path, first, novel, seen) is first
    report = seen["report"]
    assert report["meta"]["novel_length"] == len(novel)
    assert report["meta"]["shot_count"] == len(first["shots"])
    assert report["summary"]["arc_valid"]
    assert not (tmp_path / "script_result.partial.json").exists()

_SPATIAL_BUCKETS = ("frame_coverage", "frame_assets", "frame_prop_states")
_SPATIAL_SHOT_KEYS = {*_SPATIAL_BUCKETS, "spatial_continuity", "spatial_transitions"}


def _json_from_main_prompt(text):
    section = text.split("## 输出 JSON 骨架\n", 1)[1].split("## 输入小说文本", 1)[0]
    start, example, after = section.partition("```json\n")
    assert "唯一完整输出骨架" in start and example
    example, end, rest = after.partition("\n```")
    assert end and "```" not in rest
    return example


def _main_spatial_example():
    path = Path(__file__).resolve().parents[2] / "step01_script_gen/prompts/main.md"
    # Unescape only the template's braces. Do not supplement or repair the JSON.
    return json.loads(_json_from_main_prompt(path.read_text(encoding="utf-8")).format())


def test_prompt_world_state_example_is_an_executable_contract():
    from shared.spatial_contract import (
        SPACE_KINDS,
        spatial_contract_findings,
        verified_spatial_transition_indexes,
    )
    from step01_script_gen.constraints.world_state import GENERATION_CONTRACT, replay_world_state

    assert (
        'coverage 为 "full" 或 "partial" 时必须同时填写已登记的 space_id；\n'
        '画面不对应任何已登记空间实例或无法确定取景覆盖时，coverage 一律写 "unknown"，不填 space_id。'
    ) in GENERATION_CONTRACT
    assert " | ".join(json.dumps(kind) for kind in SPACE_KINDS) in GENERATION_CONTRACT
    assert "两镜空间示例：" not in GENERATION_CONTRACT
    _, marker, checklist = GENERATION_CONTRACT.partition("交稿前逐镜逐帧核对：")
    assert marker and len(checklist.splitlines()) == 3
    assert all(field in checklist for field in _SPATIAL_SHOT_KEYS)
    assert "带 basis 的 reset" in checklist

    doc = _main_spatial_example()
    first, repeated = doc["shots"]
    assert doc["spatial_contract"]["version"] == 1
    space, = doc["spatial_contract"]["spaces"]
    assert space["kind"] == "vehicle"
    assert first["index"] == 1 and "spatial_continuity" not in first
    assert first["frame_coverage"]["ff"] == {"coverage": "unknown"}
    assert first["spatial_transitions"] == []
    assert repeated["spatial_continuity"] == {"mode": "continuous", "prev_shot": first["index"]}
    assert len(repeated["keyframes"]) == 1
    for shot in (first, repeated):
        for field in ("frame_layouts", *_SPATIAL_BUCKETS):
            assert set(shot[field]) == {"ff", "lf", "kfs"}
            assert len(shot[field]["kfs"]) == len(shot["keyframes"])
        layouts = [shot["frame_layouts"][f] for f in ("ff", "lf")] + shot["frame_layouts"]["kfs"]
        for layout in layouts:
            actor, = layout
            assert {"name", "on_screen", "position", "pose", "gaze_target", "props"} <= actor.keys()
            assert actor["on_screen"] is True and actor["presence"] == "present"
            assert actor["support"]["id"] == space["id"]
            assert actor["support"]["region_id"] in {region["id"] for region in space["regions"]}

    from step01_script_gen.constraints.world_state import spatial_binding_findings
    from step01_script_gen.spatial_ledger_accept import _evidence_coverage

    prop, = doc["props"]
    assert prop["id"] == first["frame_prop_states"]["ff"][0]["id"]
    assert first["frame_layouts"]["ff"][0]["props"] == [prop["name"]]
    assert spatial_binding_findings(doc) == []
    assert spatial_contract_findings(doc) == []
    assert requires_generated_world_state(doc)
    assert blocking_generated_world_state_findings(doc) == []
    replay = replay_world_state(doc)
    assert replay["findings"] == []
    assert _evidence_coverage(doc, doc, replay["shots"]) == []
    unregistered = copy.deepcopy(doc)
    del unregistered["props"]
    assert [row["code"] for row in _evidence_coverage(unregistered, unregistered, replay["shots"])] == [
        "unregistered_prop_anchor",
    ] * 4
    assert verified_spatial_transition_indexes(doc)[repeated["index"]] == {0}


def test_storyboard_schema_declares_optional_root_prop_instances():
    from _text_gen.deepseek_schema import SCRIPT_SCHEMA

    schema = SCRIPT_SCHEMA["schema"]
    assert "props" not in schema["required"]
    prop_catalog = schema["properties"]["props"]
    assert prop_catalog["type"] == "array"
    item = prop_catalog["items"]
    assert item["type"] == "object" and item["additionalProperties"] is False
    assert set(item["required"]) == {"id", "name"}
    assert all(item["properties"][k]["type"] == "string" for k in ("id", "name"))
    assert set(_main_spatial_example()["props"][0]) == set(item["required"])


def test_prompt_world_state_hook_is_not_a_spatial_predecessor():
    from shared.spatial_contract import spatial_contract_findings

    doc = _main_spatial_example()
    assert doc["hook"]["index"] == 0
    assert "frame_layouts" in doc["hook"]
    assert not _SPATIAL_SHOT_KEYS.intersection(doc["hook"])
    assert all(shot["index"] > 0 for shot in doc["shots"])
    doc["shots"][0]["spatial_continuity"] = {"mode": "continuous", "prev_shot": 0}
    assert {row["code"] for row in spatial_contract_findings(doc)} == {"spatial_continuity_prev_unknown"}


def test_prompt_world_state_empty_shell_keeps_shape_but_loses_evidence():
    from collections import Counter

    from shared.spatial_contract import spatial_contract_findings
    from step01_script_gen.constraints.world_state import replay_world_state, spatial_binding_findings
    from step01_script_gen.spatial_ledger_accept import _evidence_coverage

    source = _main_spatial_example()
    assert _evidence_coverage(source, source, replay_world_state(source)["shots"]) == []

    shell = copy.deepcopy(source)
    for shot in shell["shots"]:
        for field in _SPATIAL_BUCKETS:
            empty = {"coverage": "unknown"} if field == "frame_coverage" else []
            shot[field] = {"ff": empty, "lf": empty, "kfs": [empty for _ in shot["keyframes"]]}

    assert blocking_generated_world_state_findings(shell) == []
    assert spatial_binding_findings(shell) == []
    assert spatial_contract_findings(shell) == []
    replay = replay_world_state(shell)
    assert replay["findings"] == []
    assert Counter(row["code"] for row in _evidence_coverage(source, shell, replay["shots"])) == {
        "empty_visible_space_ledger": 5,
        "missing_visible_prop_ledger": 4,
    }


@pytest.mark.parametrize(
    ("model", "builder_name"),
    [("deepseek-v4.1-flash", "build_prompt"), ("doubao-seed-2-1-turbo", "build_doubao_prompt")],
)
def test_full_generation_prompt_has_one_world_state_contract_and_no_stale_support_example(model, builder_name):
    from step01_script_gen.constraints.world_state import GENERATION_CONTRACT
    from step01_script_gen.orchestrator import runtime
    from step01_script_gen.prompts import append_execution_contract

    builder, system = runtime.resolve_model_prompt_profile(model)
    assert builder.__name__ == builder_name
    rendered = append_execution_contract(builder("甲查看设备。"), "")
    assert json.loads(_json_from_main_prompt(rendered)) == _main_spatial_example()
    assert rendered.endswith(GENERATION_CONTRACT) and rendered.count(GENERATION_CONTRACT) == 1
    assert (system + "\n" + rendered).count("【跨镜空间与持久状态】") == 1
    assert "输出 JSON 骨架" in system
    assert "boat_demo_1" not in rendered and "platform_demo_1" not in system


def _r10_10_h_carriage_script(shots):
    return {
        "spatial_contract": {"version": 1, "spaces": [
            {"id": "space_carriage", "name": "马车", "kind": "vehicle",
             "regions": [{"id": "cabin", "name": "车厢"}]},
        ]},
        "shots": shots,
    }


def _r10_10_h_edge_codes(script):
    from step01_script_gen.constraints.world_state import generated_world_state_findings
    return [row["code"] for row in generated_world_state_findings(script)]


def test_r10_10_h_temporal_reset_continuous_chain_exempts_edge_missing():
    s1 = _shot(1, rid="space_carriage", kind="马车")
    s2 = {"index": 2, "spatial_continuity": {"mode": "reset", "basis": "flashback"}}
    s3 = {"index": 3, "spatial_continuity": {"mode": "reset", "basis": "return to present"}}
    s4 = _shot(4, rid="space_carriage", kind="马车")
    s4["spatial_continuity"] = {"mode": "continuous", "prev_shot": 3}
    script = _r10_10_h_carriage_script([s1, s2, s3, s4])
    assert "world_generation_edge_missing" not in _r10_10_h_edge_codes(script)


def test_r10_10_h_same_timeline_ordinary_reset_still_blocked():
    s1 = _shot(1, rid="space_carriage", kind="马车")
    s2 = {"index": 2, "spatial_continuity": {"mode": "reset", "basis": "切到另一处"}}
    s3 = _shot(3, rid="space_carriage", kind="马车")
    s3["spatial_continuity"] = {"mode": "continuous", "prev_shot": 2}
    script = _r10_10_h_carriage_script([s1, s2, s3])
    assert "world_generation_edge_missing" in _r10_10_h_edge_codes(script)


def test_r10_10_h_disconnected_shot_not_linked_to_temporal_reset_still_blocked():
    s1 = _shot(1, rid="space_carriage", kind="马车")
    s2 = {"index": 2, "spatial_continuity": {"mode": "reset", "basis": "return to present"}}
    s3 = _shot(3, rid="space_carriage", kind="马车")
    # Missing spatial_continuity: not linked back to shot 2's temporal reset.
    script = _r10_10_h_carriage_script([s1, s2, s3])
    assert "world_generation_edge_missing" in _r10_10_h_edge_codes(script)


def test_r10_10_h_empty_basis_reset_still_blocked():
    s1 = _shot(1, rid="space_carriage", kind="马车")
    s2 = {"index": 2, "spatial_continuity": {"mode": "reset", "basis": ""}}
    s3 = _shot(3, rid="space_carriage", kind="马车")
    s3["spatial_continuity"] = {"mode": "continuous", "prev_shot": 2}
    script = _r10_10_h_carriage_script([s1, s2, s3])
    assert "world_generation_edge_missing" in _r10_10_h_edge_codes(script)
