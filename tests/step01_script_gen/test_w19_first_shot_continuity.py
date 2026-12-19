# -*- coding: utf-8 -*-
"""W19: deterministic cleanup for mathematically impossible first-shot continuity."""
from __future__ import annotations

from step01_script_gen.constraints import world_state as ws


def _shot(index: int, continuity=None) -> dict:
    shot = {
        "index": index,
        "keyframes": [],
        "frame_layouts": {"ff": [], "lf": []},
    }
    if continuity is not None:
        shot["spatial_continuity"] = continuity
    return shot


def _doc(shots: list[dict]) -> dict:
    return {
        "spatial_contract": {
            "version": 1,
            "spaces": [{"id": "area", "kind": "area", "regions": [{"id": "z1"}]}],
        },
        "shots": shots,
    }


def _hard(doc: dict) -> list[dict]:
    return [r for r in ws.spatial_admission_findings(doc) if r.get("severity") == "hard"]


def test_w19_first_shot_continuous_invalid_prev_is_dropped_to_zero_blocking():
    for first_index in (1, 5):
        for prev in (0, None):
            doc = _doc([_shot(first_index, {"mode": "continuous", "prev_shot": prev})])
            assert any(
                r["code"] in ("spatial_continuity_prev_unknown", "spatial_continuity_invalid")
                for r in _hard(doc)
            )
            changes = ws.repair_linked_spatial_bindings(doc)
            assert "spatial_continuity" not in doc["shots"][0]
            assert any(
                c.get("action") == "drop_impossible_first_shot_continuity"
                and c.get("shot_id") == first_index
                for c in changes
            )
            assert _hard(doc) == []
            assert ws.repair_linked_spatial_bindings(doc) == []


def test_w19_later_shot_invalid_continuous_prev_is_preserved_and_hard_blocked():
    for prev in (0, 99, None):
        continuity = {"mode": "continuous", "prev_shot": prev}
        doc = _doc([_shot(1), _shot(2, dict(continuity))])
        changes = ws.repair_linked_spatial_bindings(doc)
        assert doc["shots"][1].get("spatial_continuity") == continuity
        assert not any(
            c.get("action") == "drop_impossible_first_shot_continuity" for c in changes
        )
        assert any(
            r["code"] in ("spatial_continuity_prev_unknown", "spatial_continuity_invalid")
            and str(r.get("shot_id")) == "2"
            for r in _hard(doc)
        )


def test_w19_first_shot_reset_is_never_dropped_and_missing_basis_stays_hard():
    doc = _doc([_shot(1, {"mode": "reset"})])
    changes = ws.repair_linked_spatial_bindings(doc)
    assert doc["shots"][0].get("spatial_continuity") == {"mode": "reset"}
    assert not any(
        c.get("action") == "drop_impossible_first_shot_continuity" for c in changes
    )
    assert any(r["code"] == "spatial_reset_basis_missing" for r in _hard(doc))

    with_basis = _doc([_shot(1, {"mode": "reset", "basis": "闪回"})])
    ws.repair_linked_spatial_bindings(with_basis)
    assert with_basis["shots"][0].get("spatial_continuity") == {
        "mode": "reset", "basis": "闪回",
    }
