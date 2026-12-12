"""Real-output regression: a generated vehicle sequence cannot choose legacy silently."""
from __future__ import annotations

import copy
import json

from step01_script_gen.constraints.world_state import (
    generated_world_state_findings,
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
    return {row["code"] for row in generated_world_state_findings(script)}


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
