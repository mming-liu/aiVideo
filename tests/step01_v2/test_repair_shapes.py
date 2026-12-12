from copy import deepcopy

import pytest

from step01_v2.repair import DirectorRepair
from test_chapter import _director2


@pytest.mark.parametrize(("leaf", "value", "code", "suffix"), [
    ("framing", {"space_id": "hall", "coverage": "full", "regions_complete": True},
     "INVALID_COVERAGE", ".regions_complete"),
    ("framing", "full", "INVALID_IR", ""),
    ("events", "[]", "INVALID_IR", ""),
])
def test_invalid_typed_audit_patch_rejects_entire_response(leaf, value, code, suffix):
    source, plan = _director2()
    target = "shots[0].frames.last"
    response = {"operations": [
        {"path": target + ".visual_note", "value": "Changed note"},
        {"path": target + "." + leaf, "value": value},
    ]}
    recorded = []
    calls = []

    def suggest(packet):
        calls.append(packet)
        return deepcopy(response)

    repair = DirectorRepair(source, plan, request_compile_patch=None, request_audit_patch=suggest,
                            record=lambda event, payload: recorded.append((event, payload)))
    initial = repair.compile_initial()
    issue = {"code": "STATE_CHAIN_CONFLICT",
             "repair_targets": [{"shot_id": "1", "field_path": "frame_coverage.lf"}]}
    assert repair.repair_audit_candidate(initial, [issue], round_no=1) is None
    assert len(calls) == repair.audit_calls == 1
    assert repair.source_for(initial) == source
    assert [event for event, _ in recorded] == ["compiled_source", "rejected_patch"]
    diagnostic = recorded[-1][1]["diagnostic"]
    assert (diagnostic["code"], diagnostic["path"]) == (code, target + "." + leaf + suffix)


def test_valid_full_framing_patch_adopts_source():
    source, plan = _director2()
    target = "shots[0].frames.last"
    response = {"operations": [
        {"path": target + ".visual_note", "value": "Changed note"},
        {"path": target + ".framing", "value": {"space_id": "hall", "coverage": "full"}},
    ]}
    repair = DirectorRepair(source, plan, request_compile_patch=None, request_audit_patch=lambda _: response)
    initial = repair.compile_initial()
    issue = {"code": "STATE_CHAIN_CONFLICT",
             "repair_targets": [{"shot_id": "1", "field_path": "frame_coverage.lf"}]}
    changed = repair.repair_audit_candidate(initial, [issue], round_no=1)
    assert changed is not None, repair.last_rejection
    assert repair.source_for(changed)["shots"][0]["frames"]["last"]["framing"] == response["operations"][1]["value"]
    assert repair.source_for(initial) == source
