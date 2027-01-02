from copy import deepcopy

import pytest

from shared.plan_cache import plan_digest
from step01_v2.handoff import native_opening_contract
from step01_v2.roster_scope import project_scoped_handoff, scope_candidates, validate_scope_receipt


def _case():
    absent, active = {"state": "absent"}, {"space_id": "room", "region_id": "floor"}
    handoff = {"source_binding": {"script_revision": "r1"},
               "actors": {"historical": {"name": "旧人", "location": absent},
                          "present": {"name": "今人", "location": active},
                          "inactive": {"name": "暂离", "location": absent}},
               "props": {"artifact": {"label": "旧物", "state": "not_present"},
                         "worn": {"label": "饰物", "state": "worn", "actor_id": "present"}}}
    source = {"actors": [{"id": k, "name": v["name"]} for k, v in handoff["actors"].items()],
              "props": [{"id": k, "label": v["label"]} for k, v in handoff["props"].items()]}
    lanes = [{"lane": "present", "refs": set(), "actors": {"historical": absent, "present": active, "inactive": active},
              "props": {"artifact": {"state": "not_present"}, "worn": {"state": "worn", "actor_id": "present"}}},
             {"lane": "flashback_x", "refs": set(), "actors": {"historical": active, "present": absent, "inactive": absent},
              "props": {"artifact": {"state": "placed", "location": active}}}]
    return handoff, [{"source": source, "binding": handoff["source_binding"], "lanes": lanes, "legacy": {}}]


def test_only_positive_flashback_scope_is_suspended_and_reactivates_with_original_id():
    handoff, history = _case(); original = deepcopy(handoff)
    scoped = project_scoped_handoff(handoff, {"shot_beats": ["今人说话"]}, None,
                                    chapter_boundary=True, history=history)
    assert handoff == original
    assert set(scoped["actors"]) == {"present", "inactive"}
    assert set(scoped["props"]) == {"worn"}
    receipt = scoped["roster_scope_projection"]
    assert receipt["suspended"] == {"actors": ["historical"], "props": ["artifact"]}
    restored = project_scoped_handoff(scoped, {"shot_beats": ["旧人重现，拿起旧物"]}, None,
                                      chapter_boundary=False)
    assert restored["actors"] == original["actors"]
    assert restored["props"] == original["props"]
    assert restored["roster_scope_projection"]["restored"] == {"actors": ["historical"], "props": ["artifact"]}
    assert restored["roster_scope_projection"]["archive"] == {"actors": {}, "props": {}}


@pytest.mark.parametrize("condition", ["current_reference", "present_ref", "former_holder", "death", "identity"])
def test_scope_does_not_drop_required_or_ambiguous_identity(condition):
    handoff, history = _case(); plan, proof = {}, None
    if condition == "current_reference":
        plan = {"shot_beats": ["旧人再次出现"]}
    elif condition == "present_ref":
        history[0]["lanes"][0]["refs"] = {"historical"}
    elif condition == "former_holder":
        handoff["props"]["worn"]["former_actor_id"] = "historical"
    elif condition == "death":
        history[0]["legacy"] = {"characters": {"旧人": {"alive": False}}}
    else:
        proof = {"groups": [{"canonical": "旧人", "aliases": ["曾用名"]}]}
    assert "historical" not in scope_candidates(handoff, history, plan, proof)["actors"]


def test_absence_without_positive_history_never_suspends():
    handoff, history = _case()
    assert project_scoped_handoff(handoff, {}, None, chapter_boundary=True) == handoff
    assert project_scoped_handoff(handoff, {}, None, chapter_boundary=False, history=history) == handoff


def test_mutated_receipt_and_archive_id_reuse_rejected():
    handoff, history = _case()
    scoped = project_scoped_handoff(handoff, {}, None, chapter_boundary=True, history=history)
    receipt = scoped["roster_scope_projection"]
    with pytest.raises(ValueError, match="reuse"):
        validate_scope_receipt(receipt, [{"id": "other", "name": "旧人"}], [])
    changed = deepcopy(receipt)
    changed["archive"]["actors"]["historical"]["row"]["name"] = "假名"
    with pytest.raises(ValueError, match="Invalid roster scope"):
        validate_scope_receipt(changed)


@pytest.mark.parametrize("condition", ["persistent_state", "lost_prop", "prop_owner_alive"])
def test_persistent_state_and_prop_ownership_never_suspend(condition):
    handoff, history = _case()
    if condition == "persistent_state":
        history[0]["legacy"] = {"characters": {"旧人": {"persistent_states": [{"state": "injured"}]}}}
        assert "historical" not in scope_candidates(handoff, history, {}, None)["actors"]
    elif condition == "lost_prop":
        history[0]["legacy"] = {"lost_props": ["旧物"]}
        assert "artifact" not in scope_candidates(handoff, history, {}, None)["props"]
    else:
        handoff["props"]["worn"]["actor_id"] = "historical"
        assert "historical" not in scope_candidates(handoff, history, {}, None)["actors"]


def test_scope_receipt_rejects_stale_plan_and_opening_excludes_scoped_assets():
    handoff, history = _case()
    plan = {"shot_beats": ["今人说话"]}
    scoped = project_scoped_handoff(handoff, plan, None, chapter_boundary=True, history=history)
    receipt = scoped["roster_scope_projection"]
    assert validate_scope_receipt(receipt, plan_sha256=plan_digest(plan)) == receipt
    with pytest.raises(ValueError, match="different plan"):
        validate_scope_receipt(receipt, plan_sha256=plan_digest({"shot_beats": ["另一场"]}))
    broken = deepcopy(receipt)
    broken["suspended"] = ["historical"]
    with pytest.raises(ValueError, match="Invalid roster scope"):
        validate_scope_receipt(broken)
    source = {"plan_sha256": plan_digest(plan),
              "spaces": [{"id": "room", "kind": "area", "regions": [{"id": "floor"}]},
                         {"id": "vehicle_space", "kind": "vehicle", "scene_object": "obj_modern",
                          "regions": [{"id": "inside"}]}],
              "scene_objects": [{"id": "obj_modern", "name": "现代载具", "category": "vehicle"}]}
    opening = native_opening_contract(scoped, source)
    assert set(opening["initial"]["actors"]) == {"present", "inactive"}
    assert set(opening["initial"]["props"]) == {"worn"}
    assert opening["scene_objects"] == []
    assert [row["id"] for row in opening["spaces"]] == ["room"]
    assert opening["roster_scope_projection"] == receipt
