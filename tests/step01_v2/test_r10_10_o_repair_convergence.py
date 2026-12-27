"""Offline regression tests for R10.10-O1 (O1 framing protocol, O3 paired prop timing,
O4 stable det issue id, O5 zero-LLM deterministic salvage)."""
from __future__ import annotations

from copy import deepcopy

import pytest

from step01_script_gen.orchestrator import commit as commit_mod
from step01_v2 import frame_protocol
from step01_v2 import repair as repair_mod
from step01_v2.chapter import compile_chapter
from tests.step01_v2._factories import fresh_director2


def test_r10_10_o1_frame_guidance_clarifies_full_coverage_and_visible_actor_ids():
    guidance = frame_protocol.FRAME_GUIDANCE
    assert "full" in guidance
    assert "visible_actor_ids" in guidance
    assert "does not exclude" in guidance.lower() or "cannot hide" in guidance.lower()
    assert "partial" in guidance
    assert "exit" in guidance
    from step01_v2.author_skeleton import AUTHOR_DETAIL_PROMPT, AUTHOR_SKELETON_PROMPT
    from step01_v2.authoring import AUTHOR_PROMPT

    for prompt in (AUTHOR_PROMPT, AUTHOR_SKELETON_PROMPT):
        assert frame_protocol.PROP_IDENTITY_GUIDANCE in prompt
        assert "沿用一个 prop_id" in prompt
    for prompt in (AUTHOR_PROMPT, AUTHOR_DETAIL_PROMPT):
        assert guidance in prompt
        assert "不要在首帧提前做完动作" in prompt
        assert "时间标记由 end_ms 自动生成" in prompt
        assert "state='corpse'" in prompt


def test_r10_10_o3_paired_prop_timing_grants_last_events_set_prop_only():
    ir, plan = fresh_director2()
    prop_id = ir["props"][0]["id"]
    other_prop_id = ir["props"][1]["id"]
    # Simulate premature state transition: prop set to `not_present` on shot 1 `first.events`.
    ir["shots"][1]["frames"]["first"]["events"].append({
        "op": "set_prop",
        "prop_id": prop_id,
        "to": {"state": "not_present"},
        "basis": "premature disappearance in first frame",
    })
    compiled = compile_chapter(ir, plan)
    compiled["revision"] = "rev-o3"
    issue = {
        "code": "model_audit_PROP_CONTINUITY",
        "severity": "blocking",
        "shot_id": 2,
        "frame_id": "ff",
        "entity_id": prop_id,
        "field_path": "frame_prop_states.ff",
        "source_revision": "rev-o3",
        "repair_targets": [{"shot_id": 2, "field_path": "frame_prop_states.ff"}],
    }
    allowed, _insert, _scopes, event_scopes, _handoffs = repair_mod._allowed(
        ir, compiled, [issue], lambda: (compiled, None), require_source_revision=True,
    )
    first_path = ("shots", 1, "frames", "first", "events")
    last_path = ("shots", 1, "frames", "last", "events")
    assert first_path in allowed
    assert last_path in allowed

    # Paired last.events MUST only allow `set_prop` for `prop_id`.
    entries = event_scopes.packet(repair_mod._path)
    last_entries = [e for e in entries if e.get("path") == "shots[1].frames.last.events"]
    assert len(last_entries) == 1
    assert last_entries[0]["kind"] == "prop"
    assert last_entries[0]["entity_id"] == prop_id
    assert last_entries[0]["allowed_ops"] == ["set_prop"]

    # Positive check: moving set_prop from first -> last compiles cleanly.
    repaired_ir = deepcopy(ir)
    moved_ev = repaired_ir["shots"][1]["frames"]["first"]["events"].pop()
    repaired_ir["shots"][1]["frames"]["last"]["events"].append(moved_ev)
    recompiled = compile_chapter(repaired_ir, plan)
    assert recompiled is not None

    # Adversarial: touching another prop or a non-set_prop op on last.events is rejected.
    with pytest.raises(Exception):
        event_scopes.verify(
            last_path,
            ir["shots"][1]["frames"]["last"]["events"],
            [{"op": "set_prop", "prop_id": other_prop_id, "to": {"state": "not_present"}, "basis": "wrong prop"}],
            "shots[1].frames.last.events",
        )
    with pytest.raises(Exception):
        event_scopes.verify(
            last_path,
            ir["shots"][1]["frames"]["last"]["events"],
            [{"op": "move", "actor_id": ir["actors"][0]["id"], "to": {"space_id": "hall", "region_id": "counter"}, "basis": "wrong op"}],
            "shots[1].frames.last.events",
        )


def test_r10_10_o4_stable_det_issue_id_separates_evidence_change_from_new_regression():
    assert hasattr(commit_mod, "_pre_audit_det_stable_id")
    base = {
        "code": "frame_layout_desc_contradiction",
        "shot_id": 7,
        "frame_id": "lf",
        "entity_id": "甲",
        "field_path": "frame_layouts.lf[0].on_screen",
        "evidence": "旧文案片段",
    }
    same_id_new_evid = {**base, "evidence": "新文案片段"}
    diff_entity = {**base, "entity_id": "乙"}

    before_stable = {commit_mod._pre_audit_det_stable_id(base)}
    after_stable = {commit_mod._pre_audit_det_stable_id(same_id_new_evid)}
    assert after_stable - before_stable == set()

    before_full = {commit_mod._pre_audit_det_issue_id(base)}
    after_full = {commit_mod._pre_audit_det_issue_id(same_id_new_evid)}
    assert after_full - before_full != set()

    # Adversarial: different entity on same shot/frame/field IS a new regression.
    assert {commit_mod._pre_audit_det_stable_id(diff_entity)} - before_stable != set()


def test_r10_10_o5_deterministic_salvage_drops_regressed_shot_and_keeps_good_shot():
    ir, plan = fresh_director2()

    def _patch(packet: dict) -> dict:
        ops = []
        for up in packet["allowed_updates"]:
            if up.startswith("shots[0].") and up.endswith(".visual_note"):
                ops.append({"path": up, "value": "good-shot-1-fix"})
            elif up.startswith("shots[1].") and up.endswith(".visual_note"):
                ops.append({"path": up, "value": "regressed-shot-2-fix"})
        return {"operations": ops} if ops else {"abstain": True}

    repair = repair_mod.DirectorRepair(
        ir, plan, request_compile_patch=None, request_audit_patch=_patch, audit_limit=2,
    )
    compiled = repair.compile_initial()
    rev, _ = repair_mod._projection_revision(compiled)
    blocking = [
        {
            "code": "VISUAL_DETAIL",
            "severity": "blocking",
            "shot_id": 1,
            "entity_id": "e1",
            "field_path": "ff_desc",
            "source_revision": rev,
            "repair_targets": [{"shot_id": 1, "field_path": "ff_desc"}],
        },
        {
            "code": "VISUAL_DETAIL",
            "severity": "blocking",
            "shot_id": 2,
            "entity_id": "e2",
            "field_path": "ff_desc",
            "source_revision": rev,
            "repair_targets": [{"shot_id": 2, "field_path": "ff_desc"}],
        },
    ]
    updated, _outcomes, _acc = repair.repair_audit_batches(
        compiled, blocking, round_no=1, require_source_revision=True,
    )
    assert updated is not None
    assert hasattr(repair, "salvage_excluding_shots")

    salvaged = repair.salvage_excluding_shots(compiled, {2})
    assert salvaged is not None
    salvaged_ir = repair.source_for(salvaged)
    # Shot 1 (index 0) fix preserved; Shot 2 (index 1) reverted to baseline.
    assert salvaged_ir["shots"][0]["frames"]["first"]["visual_note"] == "good-shot-1-fix"
    assert salvaged_ir["shots"][1]["frames"]["first"]["visual_note"] == ir["shots"][1]["frames"]["first"]["visual_note"]


def test_r10_10_o1b_salvage_rejects_when_replay_world_state_or_semantic_regression_fails(monkeypatch):
    ir, plan = fresh_director2()

    def _patch(packet: dict) -> dict:
        ops = []
        for up in packet["allowed_updates"]:
            if up.startswith("shots[0].") and up.endswith(".visual_note"):
                ops.append({"path": up, "value": "good-shot-1-fix"})
            elif up.startswith("shots[1].") and up.endswith(".visual_note"):
                ops.append({"path": up, "value": "shot-2-fix"})
        return {"operations": ops} if ops else {"abstain": True}

    repair = repair_mod.DirectorRepair(
        ir, plan, request_compile_patch=None, request_audit_patch=_patch, audit_limit=2,
    )
    compiled = repair.compile_initial()
    rev, _ = repair_mod._projection_revision(compiled)
    blocking = [
        {
            "code": "VISUAL_DETAIL", "severity": "blocking", "shot_id": 1,
            "entity_id": "e1", "field_path": "ff_desc", "source_revision": rev,
            "repair_targets": [{"shot_id": 1, "field_path": "ff_desc"}],
        },
        {
            "code": "VISUAL_DETAIL", "severity": "blocking", "shot_id": 2,
            "entity_id": "e2", "field_path": "ff_desc", "source_revision": rev,
            "repair_targets": [{"shot_id": 2, "field_path": "ff_desc"}],
        },
    ]
    updated, _outcomes, _acc = repair.repair_audit_batches(
        compiled, blocking, round_no=1, require_source_revision=True,
    )
    assert updated is not None

    # 1. If detect_semantic_regressions reports a regression on the salvaged subset -> MUST return None.
    monkeypatch.setattr(
        repair_mod, "detect_semantic_regressions",
        lambda *_a, **_k: [{"code": "REVERTED_EXIT", "shot_id": 1}],
    )
    assert repair.salvage_excluding_shots(compiled, {2}) is None

    # 2. If replay_world_state reports a finding on the salvaged subset -> MUST return None.
    monkeypatch.setattr(repair_mod, "detect_semantic_regressions", lambda *_a, **_k: [])
    monkeypatch.setattr(
        "step01_script_gen.constraints.world_state.replay_world_state",
        lambda _comp: {"findings": [{"code": "world_visible_person_missing"}]},
    )
    assert repair.salvage_excluding_shots(compiled, {2}) is None


def test_r10_10_o1b_salvage_preserves_samples_insert_and_updates_batch_effect():
    ir, plan = fresh_director2()
    sample_obj = {
        "segment_index": 0,
        "offset_ms": 500,
        "framing": deepcopy(ir["shots"][0]["frames"]["first"]["framing"]),
        "visual_note": "salvaged-inserted-sample",
        "events": [],
    }

    def _patch(packet: dict) -> dict:
        ops = []
        # Shot 1 (index 0): insert a sample frame (real director/2 `insert` op format).
        if "shots[0].frames.samples" in (packet.get("allow_samples_insert") or []):
            ops.append({"path": "shots[0].frames.samples", "insert": 0, "value": deepcopy(sample_obj)})
        for up in packet["allowed_updates"]:
            if up.startswith("shots[1].") and up.endswith(".visual_note"):
                ops.append({"path": up, "value": "drop-me-shot-2"})
        return {"operations": ops} if ops else {"abstain": True}

    repair = repair_mod.DirectorRepair(
        ir, plan, request_compile_patch=None, request_audit_patch=_patch, audit_limit=2,
    )
    compiled = repair.compile_initial()
    rev, _ = repair_mod._projection_revision(compiled)
    blocking = [
        {
            "code": "model_audit_PROP_CONTINUITY", "severity": "blocking", "shot_id": 1,
            "frame_id": "", "entity_id": ir["props"][0]["id"],
            "field_path": "frame_prop_states", "source_revision": rev,
            "repair_targets": [{"shot_id": 1, "field_path": "frame_prop_states"}],
        },
        {
            "code": "VISUAL_DETAIL", "severity": "blocking", "shot_id": 2,
            "entity_id": "e2", "field_path": "ff_desc", "source_revision": rev,
            "repair_targets": [{"shot_id": 2, "field_path": "ff_desc"}],
        },
    ]
    updated, _outcomes, _acc = repair.repair_audit_batches(
        compiled, blocking, round_no=1, require_source_revision=True,
    )
    assert updated is not None
    base_sample_count = len(ir["shots"][0]["frames"]["samples"])
    assert len(repair.source_for(updated)["shots"][0]["frames"]["samples"]) == base_sample_count + 1

    salvaged = repair.salvage_excluding_shots(compiled, {2})
    assert salvaged is not None
    sal_ir = repair.source_for(salvaged)
    # Shot 1 inserted sample preserved via _apply(); shot 2 dropped back to baseline.
    assert len(sal_ir["shots"][0]["frames"]["samples"]) == base_sample_count + 1
    assert sal_ir["shots"][0]["frames"]["samples"][0]["visual_note"] == "salvaged-inserted-sample"
    assert sal_ir["shots"][1]["frames"]["first"]["visual_note"] == ir["shots"][1]["frames"]["first"]["visual_note"]
    # Batch effect metadata updated accurately.
    eff = repair.last_batch_effect
    assert eff["partial_salvage"] is True
    assert eff["changed_shots"] == [1]
    assert eff["salvaged_dropped_shots"] == [2]
    assert eff["salvaged_operations"] == 1


# ---------------------------------------------------------------------------
# R10.10-O2 regression tests (O2 alias empty-shot, O6 projection ledger,
# O7 frame_prop_states weapon_holder)
# ---------------------------------------------------------------------------


def test_r10_10_o2_empty_shot_respects_registered_actor_alias():
    from step01_script_gen.quality_issues import _frame_layout_desc_contradiction_issues

    # Positive: "只剩肖管事立于岸边" with name="杨府肖管事" and aliases=["肖管事"] -> 0 false positives.
    shot_ok = {
        "lf_desc": "只剩肖管事立于岸边，目送马车远去。",
        "frame_layouts": {
            "lf": [{"name": "杨府肖管事", "aliases": ["肖管事"], "on_screen": True}],
        },
    }
    assert _frame_layout_desc_contradiction_issues(shot_ok, 1) == []

    # Adversarial: truly empty shot ("水面上只剩空船漂浮") with on_screen=True -> MUST still report.
    shot_empty = {
        "lf_desc": "水面上只剩空船漂浮。",
        "frame_layouts": {
            "lf": [{"name": "杨府肖管事", "aliases": ["肖管事"], "on_screen": True}],
        },
    }
    issues = _frame_layout_desc_contradiction_issues(shot_empty, 1)
    assert any(i.code == "frame_layout_desc_contradiction" for i in issues)


def test_r10_10_o6_ledger_distinguishes_ir_write_from_projection_change():
    ir, plan = fresh_director2()
    actor_id = ir["actors"][0]["id"]
    ir["shots"][0]["frames"]["first"]["framing"]["coverage"] = "full"
    ir["shots"][0]["frames"]["first"]["framing"].pop("included_regions", None)
    ir["shots"][0]["frames"]["first"]["framing"].pop("regions_complete", None)
    ir["shots"][0]["frames"]["first"]["framing"]["visible_actor_ids"] = [actor_id]

    def _clear_vis_patch(packet: dict) -> dict:
        target = "shots[0].frames.first.framing"
        if target in packet["allowed_updates"]:
            new_fr = deepcopy(packet["target_shots"]["shots[0]"]["frames"]["first"]["framing"])
            new_fr["visible_actor_ids"] = []
            return {"operations": [{"path": target, "value": new_fr}]}
        return {"abstain": True}

    repair = repair_mod.DirectorRepair(
        ir, plan, request_compile_patch=None, request_audit_patch=_clear_vis_patch, audit_limit=2,
    )
    compiled = repair.compile_initial()
    rev, _ = repair_mod._projection_revision(compiled)
    blocking = [{
        "code": "model_audit_SUBJECT_MISSING_FROM_LAYOUT", "severity": "blocking",
        "shot_id": 1, "frame_id": "ff", "entity_id": actor_id,
        "field_path": "frame_layouts.ff", "source_revision": rev,
        "repair_targets": [{"shot_id": 1, "field_path": "frame_layouts.ff"}],
    }]
    updated, _outcomes, acc = repair.repair_audit_batches(
        compiled, blocking, round_no=1, require_source_revision=True,
    )
    assert updated is not None
    assert "operations_applied" in acc
    assert "projection_changed_shots" in acc
    assert "noop_projection_operations" in acc
    assert "salvaged_operations" in acc
    assert acc["operations_applied"] >= 1
    assert acc["projection_changed_shots"] == []
    assert acc["noop_projection_operations"] >= 1

    # Positive contrast: real visual_note edit DOES register in projection_changed_shots.
    def _visual_patch(packet: dict) -> dict:
        ops = [
            {"path": up, "value": "visible-projection-change"}
            for up in packet["allowed_updates"]
            if up.startswith("shots[0].") and up.endswith(".visual_note")
        ]
        return {"operations": ops} if ops else {"abstain": True}

    repair2 = repair_mod.DirectorRepair(
        ir, plan, request_compile_patch=None, request_audit_patch=_visual_patch, audit_limit=2,
    )
    compiled2 = repair2.compile_initial()
    rev2, _ = repair_mod._projection_revision(compiled2)
    blocking2 = [{
        "code": "VISUAL_DETAIL", "severity": "blocking", "shot_id": 1,
        "entity_id": "e1", "field_path": "ff_desc", "source_revision": rev2,
        "repair_targets": [{"shot_id": 1, "field_path": "ff_desc"}],
    }]
    updated2, _o2, acc2 = repair2.repair_audit_batches(
        compiled2, blocking2, round_no=1, require_source_revision=True,
    )
    assert updated2 is not None
    assert 1 in acc2["projection_changed_shots"]


def test_r10_10_o7_weapon_holder_reads_v2_frame_prop_states():
    from step01_script_gen.validation_parts.props_weapons import _check_weapon_holder

    # Positive: frame_layouts.props empty, but frame_prop_states.ff anchors the weapon via holder.
    shot_held = {
        "index": 1,
        "ff_desc": "寒光一闪，短刃直指前方。",
        "frame_layouts": {"ff": [{"name": "甲", "on_screen": True, "props": []}]},
        "frame_prop_states": {
            "ff": [{"id": "dagger", "label": "短刃", "state": "held", "holder": "甲"}],
        },
    }
    assert _check_weapon_holder([shot_held], None)["issues"] == []

    # Adversarial 1: state == "not_present" -> MUST still report weapon_holder.
    shot_missing = deepcopy(shot_held)
    shot_missing["frame_prop_states"]["ff"] = [{"id": "dagger", "label": "短刃", "state": "not_present"}]
    assert any("weapon_holder" in str(x) or "短刃" in str(x) for x in _check_weapon_holder([shot_missing], None)["issues"])

    # Adversarial 2: empty holder and non-anchored state -> MUST still report weapon_holder.
    shot_floating = deepcopy(shot_held)
    shot_floating["frame_prop_states"]["ff"] = [{"id": "dagger", "label": "短刃", "state": "unknown", "holder": ""}]
    assert any("weapon_holder" in str(x) or "短刃" in str(x) for x in _check_weapon_holder([shot_floating], None)["issues"])


def test_r10_10_o2b_collect_structured_issues_passes_script_character_aliases():
    from step01_script_gen.quality_issues import collect_structured_issues

    # Real V2 shape: frame_layouts.lf has NO `aliases` field; aliases live in script["characters"].
    script_ok = {
        "characters": [
            {
                "identifier": "杨府肖管事",
                "name": "杨府肖管事",
                "aliases": ["肖管事"],
                "address_forms": [{"term": "老肖", "by": ""}],
            }
        ],
        "shots": [
            {
                "index": 1,
                "duration_sec": 4.0,
                "ff_desc": "杨府肖管事站在岸边。",
                "lf_desc": "只剩肖管事立于岸边，目送马车远去。",
                "frame_layouts": {
                    "ff": [{"name": "杨府肖管事", "on_screen": True}],
                    "lf": [{"name": "杨府肖管事", "on_screen": True}],
                },
            }
        ],
    }
    issues_ok, _failed, _ver = collect_structured_issues(
        script_ok, set(), set(), checklist_runner=lambda _s: {"results": {}},
    )
    assert not any(
        i.code == "frame_layout_desc_contradiction" for i in issues_ok
    ), issues_ok

    # Adversarial: truly empty shot with no named actor or alias -> MUST still report.
    script_empty = deepcopy(script_ok)
    script_empty["shots"][0]["lf_desc"] = "水面上只剩空船漂浮。"
    issues_empty, _failed2, _ver2 = collect_structured_issues(
        script_empty, set(), set(), checklist_runner=lambda _s: {"results": {}},
    )
    assert any(i.code == "frame_layout_desc_contradiction" for i in issues_empty)


def test_r10_10_r_time_of_day_repair_and_enum_validation():
    from step01_v2 import repair as repair_mod

    ir, plan = fresh_director2()
    # Ensure shot 1 has a valid initial time_of_day (night) that differs from shot 0 (dusk).
    ir["shots"][0]["visual"]["time_of_day"] = "dusk"
    ir["shots"][1]["visual"]["time_of_day"] = "night"

    def _valid_patch(_packet):
        return {
            "operations": [
                {"path": "shots[1].visual.time_of_day", "value": "dusk"}
            ]
        }

    repair = repair_mod.DirectorRepair(
        ir, plan, request_compile_patch=None, request_audit_patch=_valid_patch, audit_limit=2,
    )
    compiled = repair.compile_initial()
    rev, _ = repair_mod._projection_revision(compiled)
    blocking = [{
        "code": "time_of_day_jump",
        "severity": "hard",
        "shot_id": 2,
        "field_path": "time_of_day",
        "source_revision": rev,
        "related_shot_ids": ["1"],
        "repair_targets": [{"shot_id": "2", "field_path": "time_of_day"}],
    }]
    updated, outcomes, acc = repair.repair_audit_batches(
        compiled, blocking, round_no=1, require_source_revision=True,
    )
    assert updated is not None, f"expected accepted patch, got outcomes={outcomes} acc={acc}"
    assert updated["shots"][1]["time_of_day"] == "dusk"
    assert acc["projection_changed_shots"] == [2]
    assert acc["noop_projection_operations"] == 0

    # Adversarial: invalid enum value ("midnight") must be rejected and NOT adopted.
    def _invalid_patch(_packet):
        return {
            "operations": [
                {"path": "shots[1].visual.time_of_day", "value": "midnight"}
            ]
        }

    repair_bad = repair_mod.DirectorRepair(
        ir, plan, request_compile_patch=None, request_audit_patch=_invalid_patch, audit_limit=2,
    )
    compiled_bad = repair_bad.compile_initial()
    rev_bad, _ = repair_mod._projection_revision(compiled_bad)
    blocking_bad = [{**blocking[0], "source_revision": rev_bad}]
    updated_bad, outcomes_bad, _acc_bad = repair_bad.repair_audit_batches(
        compiled_bad, blocking_bad, round_no=1, require_source_revision=True,
    )
    assert updated_bad is None
    assert outcomes_bad[0]["status"] != "accepted"


def test_r10_10_s1_weapon_holder_reads_real_compiled_appearance():
    from step01_script_gen.validation_parts.props_weapons import _check_weapon_holder

    ir, plan = fresh_director2()
    ir["props"].append({"id": "short_blade", "label": "短刃"})
    ir["initial"]["props"]["short_blade"] = {"state": "held", "actor_id": "staff"}
    ir["shots"][0]["frames"]["first"]["visual_note"] = "寒光一闪，短刃直指前方。"

    compiled = compile_chapter(ir, plan)
    blade_rows = [
        r for r in compiled["shots"][0]["frame_prop_states"]["ff"]
        if r.get("id") == "short_blade"
    ]
    assert len(blade_rows) == 1
    assert blade_rows[0]["appearance"] == "短刃"
    assert "label" not in blade_rows[0]

    assert _check_weapon_holder(compiled["shots"], None)["issues"] == []

    # Adversarial: when the weapon prop is marked not_present or omitted, weapon_holder still fires.
    tampered_not_present = deepcopy(compiled["shots"])
    for row in tampered_not_present[0]["frame_prop_states"]["ff"]:
        if row.get("id") == "short_blade":
            row["state"] = "not_present"
    assert any(
        "weapon_holder" in str(x) or "短刃" in str(x)
        for x in _check_weapon_holder(tampered_not_present, None)["issues"]
    )

    tampered_omitted = deepcopy(compiled["shots"])
    tampered_omitted[0]["frame_prop_states"]["ff"] = [
        row for row in tampered_omitted[0]["frame_prop_states"]["ff"]
        if row.get("id") != "short_blade"
    ]
    assert any(
        "weapon_holder" in str(x) or "短刃" in str(x)
        for x in _check_weapon_holder(tampered_omitted, None)["issues"]
    )


def test_r10_10_s3_projection_diff_tracks_prompt_and_zero_auth_sets_last_rejection():
    ir, plan = fresh_director2()

    def _prompt_patch(_packet):
        return {
            "operations": [
                {"path": "shots[0].visual.prompt", "value": "更新后的总构图提示词，光影层次清晰。"}
            ]
        }

    repair = repair_mod.DirectorRepair(
        ir, plan, request_compile_patch=None, request_audit_patch=_prompt_patch, audit_limit=2,
    )
    compiled = repair.compile_initial()
    rev, _ = repair_mod._projection_revision(compiled)
    blocking = [{
        "code": "VISUAL_DETAIL",
        "severity": "blocking",
        "shot_id": 1,
        "entity_id": "e1",
        "field_path": "prompt",
        "source_revision": rev,
        "repair_targets": [{"shot_id": "1", "field_path": "prompt"}],
    }]
    updated, outcomes, acc = repair.repair_audit_batches(
        compiled, blocking, round_no=1, require_source_revision=True,
    )
    assert updated is not None, f"expected accepted patch, got outcomes={outcomes} acc={acc}"
    assert acc["projection_changed_shots"] == [1]
    assert acc["noop_projection_operations"] == 0

    # Zero-batch / authorized == 0 must overwrite stale last_rejection with 'no_authorized_targets'.
    repair_none = repair_mod.DirectorRepair(
        ir, plan, request_compile_patch=None, request_audit_patch=_prompt_patch, audit_limit=2,
    )
    compiled_none = repair_none.compile_initial()
    rev_none, _ = repair_mod._projection_revision(compiled_none)
    repair_none.last_rejection = "stale_error"
    unauth_blocking = [{
        "code": "UNMAPPED_ISSUE",
        "severity": "blocking",
        "shot_id": 1,
        "entity_id": "e1",
        "field_path": "duration_sec",
        "source_revision": rev_none,
        "repair_targets": [{"shot_id": "1", "field_path": "duration_sec"}],
    }]
    res_none, _o_none, acc_none = repair_none.repair_audit_batches(
        compiled_none, unauth_blocking, round_no=1, require_source_revision=True,
    )
    assert res_none is None
    assert acc_none["authorized"] == 0
    assert repair_none.last_rejection == "no_authorized_targets"
