"""Targeted offline regression tests for R8 Batch 2 (R8-06 unified authorization & R8-07 pre-audit gating)."""
from __future__ import annotations

from copy import deepcopy

from step01_v2.chapter import compile_chapter
from step01_v2.repair import DirectorRepair, _verified_v2_targets
from tests.step01_v2.test_chapter import _director2


def _compiled_fixture():
    ir, plan = _director2()
    ir, plan = deepcopy(ir), deepcopy(plan)
    projected = compile_chapter(ir, plan)
    projected["revision"] = "rev-current"
    return ir, plan, projected


def _valid_prop_leaf(projected, prop_id: str) -> str:
    prop_table = projected["shots"][0]["frame_prop_states"]["lf"]
    if isinstance(prop_table, list):
        for i, row in enumerate(prop_table):
            if isinstance(row, dict) and (row.get("id") == prop_id or row.get("prop_id") == prop_id):
                return f"frame_prop_states.lf[{i}]"
        raise AssertionError(f"prop_id {prop_id!r} not found in frame_prop_states.lf: {prop_table!r}")
    return f"frame_prop_states.lf.{prop_id}"


def test_r8_06_legitimate_prop_continuity_empty_targets_authorized():
    ir, plan, projected = _compiled_fixture()
    prop_id = ir["props"][0]["id"]
    prop_key = _valid_prop_leaf(projected, prop_id)
    issue = {
        "code": "PROP_CONTINUITY",
        "shot_id": 1,
        "frame_id": "lf",
        "entity_id": prop_id,
        "field_path": prop_key,
        "source_revision": "rev-current",
        "evidence": f"shot 1 lf prop {prop_id} continuity mismatch",
        "message": f"prop {prop_id} continuity mismatch at lf",
        "repair_targets": [],
        "repairable": False,
    }
    targets = _verified_v2_targets(ir, projected, issue)
    assert len(targets) == 1
    assert targets[0]["entity_id"] == prop_id
    assert targets[0]["field_path"] == prop_key

    repair = DirectorRepair(
        ir,
        plan,
        request_compile_patch=lambda _pkt: {"abstain": True},
        request_audit_patch=lambda _pkt: {"abstain": True},
    )
    compiled = repair.compile_initial()
    compiled["revision"] = "rev-current"
    assert repair.has_authorized_targets(compiled, [issue]) is True


def test_r8_06_forged_diagnostics_rejected():
    ir, _plan, projected = _compiled_fixture()
    actor_id = ir["actors"][0]["id"]
    prop_id = ir["props"][0]["id"]
    valid_prop_leaf = _valid_prop_leaf(projected, prop_id)

    forged_cases = [
        # 1. Prop error code pointing at actor entity
        {
            "code": "PROP_CONTINUITY",
            "shot_id": 1,
            "frame_id": "lf",
            "entity_id": actor_id,
            "field_path": valid_prop_leaf,
            "source_revision": "rev-current",
            "evidence": "forged entity kind",
            "message": "forged entity kind",
        },
        # 2. Declared ff but path points at lf
        {
            "code": "PROP_CONTINUITY",
            "shot_id": 1,
            "frame_id": "ff",
            "entity_id": prop_id,
            "field_path": valid_prop_leaf,
            "source_revision": "rev-current",
            "evidence": "frame mismatch",
            "message": "frame mismatch",
        },
        # 3. Bare root table path
        {
            "code": "PROP_CONTINUITY",
            "shot_id": 1,
            "frame_id": "lf",
            "entity_id": prop_id,
            "field_path": "frame_prop_states",
            "source_revision": "rev-current",
            "evidence": "bare root table",
            "message": "bare root table",
        },
        # 4. Stale / forged source_revision
        {
            "code": "PROP_CONTINUITY",
            "shot_id": 1,
            "frame_id": "lf",
            "entity_id": prop_id,
            "field_path": valid_prop_leaf,
            "source_revision": "rev-stale-999",
            "evidence": "stale revision",
            "message": "stale revision",
        },
        # 5. Missing source_revision (P1-1)
        {
            "code": "PROP_CONTINUITY",
            "shot_id": 1,
            "frame_id": "lf",
            "entity_id": prop_id,
            "field_path": valid_prop_leaf,
            "evidence": "missing source_revision",
            "message": "missing source_revision",
        },
        # 6. Empty / missing evidence even when message is non-empty (P1-1)
        {
            "code": "PROP_CONTINUITY",
            "shot_id": 1,
            "frame_id": "lf",
            "entity_id": prop_id,
            "field_path": valid_prop_leaf,
            "source_revision": "rev-current",
            "evidence": "",
            "message": "non-empty message without evidence",
        },
    ]

    for idx, bad_issue in enumerate(forged_cases):
        bad = deepcopy(bad_issue)
        bad["repair_targets"] = []
        assert _verified_v2_targets(ir, projected, bad) == [], f"case {idx} should be rejected"
