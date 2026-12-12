"""T20--T22: the exact same typed fields cross both Director write boundaries."""
from copy import deepcopy

import pytest
from test_mixed_space_handoff import _mixed

from step01_v2.chapter import compile_chapter
from step01_v2.compiler import SpatialIrError
from step01_v2.repair import DirectorRepair

_ISSUE = {"code": "STATE_CHAIN_CONFLICT",
          "repair_targets": [{"shot_id": "1", "field_path": "frame_coverage.lf"}]}
_FRAME_PATH = "shots[0].frames.last.framing"


@pytest.mark.parametrize(("error", "leaf", "value"), [
    (None, None, None),
    ("UNKNOWN_REFERENCE", "visible_actor_ids", ["unregistered"]),
    ("UNKNOWN_REFERENCE", "additional_views", [{"space_id": "cabin", "coverage": "partial",
                                                "included_regions": ["unregistered"], "regions_complete": True}]),
])
def test_repair_and_compiler_accept_or_reject_same_multispace_framing(error, leaf, value):
    src, plan = _mixed()
    proposed = deepcopy(src)
    frame = proposed["shots"][0]["frames"]["last"]
    framing = frame["framing"]
    src["shots"][0]["frames"]["last"]["framing"] = {"space_id": "hall", "coverage": "full"}
    if leaf:
        framing[leaf] = value
    recorded = []
    response = {"operations": [{"path": _FRAME_PATH, "value": framing}]}
    repair = DirectorRepair(src, plan, request_compile_patch=None,
                            request_audit_patch=lambda _: response,
                            record=lambda event, data: recorded.append((event, data)))
    initial = repair.compile_initial()

    if error:
        with pytest.raises(SpatialIrError) as direct:
            compile_chapter(proposed, plan)
        assert direct.value.code == error
        assert repair.repair_audit_candidate(initial, [_ISSUE], round_no=1) is None
        assert recorded[-1][1]["diagnostic"] == direct.value.as_dict()
    else:
        expected = compile_chapter(proposed, plan)
        actual = repair.repair_audit_candidate(initial, [_ISSUE], round_no=1)
        assert actual == expected, repair.last_rejection
        assert repair.source_for(actual) == proposed
    assert repair.source_for(initial) == src
