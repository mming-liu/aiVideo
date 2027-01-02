"""Advisory refinement cannot discard a strictly diagnosed chapter witness."""
from copy import deepcopy

import pytest

from step01_script_gen import plan_voice_route as route


OPTIONAL = [{"requirement_id": "R1", "reasons": ["source_coverage_budget_pressure"]}]


@pytest.mark.parametrize("old_ok,new_ok,raises", [(True, False, True), (True, True, False),
                                                 (False, False, False), (False, True, False)])
def test_optional_monotonic_witness_guard(monkeypatch, old_ok, new_ok, raises):
    before = {"facts": [{"id": "F1", "requirements": [{"id": "R1"}]}]}
    candidate = {"facts": [{"id": "F1", "requirements": [{"id": "R1"}, {"id": "R1.s1"}]}]}
    snapshots = deepcopy((before, candidate))
    received = []
    def witness(skeleton, catalog, menu, novel, cap, budget):
        received.append((skeleton, catalog, cap, budget))
        return ({"witness": True} if (old_ok if skeleton is before else new_ok) else None), {"semantic_approval": False}
    monkeypatch.setattr(route, "skeleton_mechanical_candidate", witness)
    monkeypatch.setattr(route, "skeleton_selection_catalog", lambda *args: "original-catalog")
    if raises:
        with pytest.raises(route.VoiceCompileError) as err:
            route._guard_optional_refinement_witness(before, candidate, "new-catalog", OPTIONAL, {}, "", 15, 680)
        assert err.value.code == "carrier_refinement_regressed"
    else:
        route._guard_optional_refinement_witness(before, candidate, "new-catalog", OPTIONAL, {}, "", 15, 680)
    assert (before, candidate) == snapshots
    assert received[0] == (candidate, "new-catalog", 15, 680)
    if not new_ok:
        assert received[1] == (before, "original-catalog", 15, 680)
    else:
        assert len(received) == 1


def test_mandatory_or_unbudgeted_refinement_keeps_existing_authority(monkeypatch):
    def forbidden(*args):
        raise AssertionError("optional witness guard must not override mandatory or unbudgeted refinement")
    monkeypatch.setattr(route, "skeleton_mechanical_candidate", forbidden)
    mandatory = [{"requirement_id": "R1", "reasons": ["no_eligible_individual_source"]}]
    route._guard_optional_refinement_witness({"before": 1}, {"after": 2}, [], mandatory, {}, "", 15, 680)
    route._guard_optional_refinement_witness({"before": 1}, {"after": 2}, [], OPTIONAL, {}, "", 15, None)
    route._guard_optional_refinement_witness({"same": 1}, {"same": 1}, [], OPTIONAL, {}, "", 15, 680)
