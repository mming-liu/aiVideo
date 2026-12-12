import json
from collections import Counter
from copy import deepcopy
from types import SimpleNamespace

import pytest

from _text_gen.agent_plan_provider import preview_wire
from step01_script_gen import main
from step01_script_gen.orchestrator import repair_feedback, repair_prompt
from step01_script_gen.orchestrator.repair_feedback import coded_line
from step01_script_gen.quality_issues import Issue, _persistent_state_dropped_issues


def _shot(index, a=(), b=(), **kw):
    def frame(states):
        return [{"name": "Role", "states": list(states), "on_screen": True}]
    return {"index": index, "scene": "same", "frame_layouts": {"ff": frame(a), "lf": frame(b)}, **kw}


def test_remove_only_exact_legacy_echo_keep_other_checks_and_targets():
    issue = Issue("rule", "hard", "diagnostic", shot_id=2, related_shot_ids=["1"])
    issues = [issue.to_dict()]
    result = repair_feedback.deterministic_lines(
        issues, {"shot_2": ["diagnostic", "independent legacy check"], "shot_1": ["diagnostic"]},
        {"shot_2": {}, "shot_1": {}},
    )
    assert result == {"shot_2": ["[rule] diagnostic", "independent legacy check"], "shot_1": ["diagnostic"]}
    assert issues == [issue.to_dict()]


def test_group_compacts_feedback_not_frame_checks_and_keeps_separate_lanes():
    # Generic embedded prop, no novel text.
    sticky = "\u6346\u7ed1"
    initial = _shot(1, b=[sticky])
    issues = _persistent_state_dropped_issues({"shots": [
        initial, _shot(2), _shot(3, spatial_continuity={"mode": "reset", "basis": "flashback"}),
    ]})
    assert Counter((issue.shot_id, issue.frame_id) for issue in issues) == {
        (2, "ff"): 1, (2, "lf"): 1, (3, "ff"): 1, (3, "lf"): 1,
    }
    records = [issue.to_dict() for issue in issues]
    picked = repair_feedback.deterministic_lines(records, {"shot_1": [i.message for i in issues]},
                                                   {"shot_1": {}, "shot_2": {}, "shot_3": {}})
    rendered, tasks = repair_feedback.group_state_inheritance(picked, records)
    assert "shot_1" not in rendered
    assert all(not lines for lines in rendered.values())
    assert len(tasks) == 2
    paths = ["frame_layouts.ff[0].props", "frame_layouts.ff[0].states",
             "frame_layouts.lf[0].props", "frame_layouts.lf[0].states"]
    assert [task["targets"] for task in tasks] == [{"shot_2": paths}, {"shot_3": paths}]
    assert issues[0].to_dict() == records[0]


def test_actual_repair_entry_only_sends_one_task_and_does_not_skip_a_new_blocker(monkeypatch):
    sticky = "\u6346\u7ed1"
    script = {"shots": [_shot(1, b=[sticky]), _shot(2), _shot(3)]}
    raw = [i.to_dict() for i in _persistent_state_dropped_issues(script)]
    raw.append(Issue("other_rule", "hard", "Separate actionable defect", shot_id=2).to_dict())
    mirrored = {"shot_1": [rec["message"] for rec in raw[:-1]],
                "shot_2": [rec["message"] for rec in raw if rec["shot_id"] == 2],
                "shot_3": [rec["message"] for rec in raw if rec["shot_id"] == 3]}
    calls = []
    def capture(req):
        calls.append(req)
        return SimpleNamespace(success=False, error="stop before network")
    monkeypatch.setattr(main, "_collect_repair_warnings", lambda *_: {"shots": mirrored, "issues": raw})
    monkeypatch.setattr(main, "create_service", lambda *_: SimpleNamespace(generate=capture))
    assert main._repair_shot_warnings(script, "", max_rounds=1) == script
    req, = calls
    for prompt in (req.user_prompt, req.user_inputs[-1]["content"]):
        assert prompt.count("STATE INHERITANCE") == 1
        assert prompt.count("Separate actionable defect") == 1
        assert '"shot_2":["frame_layouts.ff[0].props"' in prompt
        assert '"shot_3":["frame_layouts.ff[0].props"' in prompt
        assert 'frame_layouts.lf[0].states' in prompt
        assert raw[0]["message"] not in prompt


@pytest.mark.parametrize("separate", ["entity_id", "kind", "origin_shot", "state", "lane_epoch"])
def test_one_frame_with_same_code_but_different_context_is_not_absorbed(separate):
    issue = Issue("persistent_state_dropped", "hard", "first frame", shot_id=1, frame_id="ff",
                  entity_id="Actor", repair_group={"origin_shot": "0", "kind": "restraint",
                                                   "state": "restrained", "lane_epoch": 0},
                  repair_targets=[{"shot_id": "1", "field_path": "frame_layouts.ff[0].states"}])
    first = issue.to_dict()
    next_frame = deepcopy(first)
    next_frame["message"] = "last frame"
    next_frame["repair_targets"][0]["field_path"] = "frame_layouts.lf[0].states"
    isolated = deepcopy(first)
    isolated["message"] = "distinct frame"
    if separate == "entity_id":
        isolated[separate] = "Other actor"
    else:
        isolated["repair_group"][separate] = 1 if separate == "lane_epoch" else "other"
    recs = [first, next_frame, isolated]
    lines = {"shot_1": [coded_line(r) for r in recs]}
    shown, tasks = repair_feedback.group_state_inheritance(lines, recs)
    assert len(tasks) == 1
    assert shown == {"shot_1": ["[persistent_state_dropped] distinct frame"]}
    assert len(tasks[0]["targets"]["shot_1"]) == 2


def test_structured_repair_wire_compacts_json_without_changing_evidence(monkeypatch):
    shot = _shot(1, a=["case stays attached"], b=["case stays attached"])
    shot["shot_note"] = 'Keep  original spacing and "quoted text".'
    shots = {"shot_1": shot}
    picked = {"shot_1": ["[rule] keep state"]}
    state = {"1": {"support": "seat", "before": ["carrier", "case"]}}
    feedback = {
        "shots": {"shot_1": {"warnings": picked["shot_1"], "audit_issues": [
            {"field_path": "frame_layouts.ff", "evidence": "line one\nline two"},
        ]}},
    }
    monkeypatch.setattr(repair_prompt, "build_world_state_context", lambda *_: state)
    turns = [
        repair_prompt.build_input_turn(picked, shots, None, "", [], script={}),
        repair_prompt.build_repair_turn(feedback, "", "", "", shots, picked),
    ]
    payloads = [{"hook": None, "shots": shots, "world_state_read_only": state}, feedback]
    versions = []
    for compact in (True, False):
        user_inputs = []
        for content, expected in zip(turns, payloads, strict=True):
            start, remainder = content.split("```json\n", 1)
            block, end = remainder.split("\n```", 1)
            assert json.loads(block) == expected
            if not compact:
                block = json.dumps(expected, ensure_ascii=False, indent=1)
            user_inputs.append({"role": "user", "content": start + "```json\n" + block + "\n```" + end})
        req = main.TextGenerationRequest(system_prompt="repair", user_prompt="fallback", user_inputs=user_inputs)
        payload, wire = preview_wire(req)
        assert payload["messages"][1:] == user_inputs
        versions.append(len(wire))
    assert versions[0] < versions[1]
