"""Offline regressions for repair scheduling, repair scope and effective speech fit."""
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from shared.quality_gate import compute_script_revision
from shared.speech_execution import gate_problems, rejects
from step01_script_gen.orchestrator import repair_round as rr
from step01_script_gen.orchestrator import repair_targets as rt
from step01_script_gen.quality_issues import Issue
from tests.shared.test_speech_execution import make_script, make_shot, make_window
from tests.step01_script_gen.test_repair_acceptance import _collect_by_tags, _shot


def _run(monkeypatch, script, replacements, *, effect=None, audit=(), retry=None):
    diag, requests = [], []

    def generate(req):
        requests.append(req)
        data = {"shot_replacements": [
            {"shot_id": str(s["index"]), "shot": s} for s in replacements
        ]}
        return SimpleNamespace(success=True, text=json.dumps(data, ensure_ascii=False), usage={})

    monkeypatch.setattr(rr._mrt, "create_service", lambda *_: SimpleNamespace(generate=generate))
    after = rr._repair_shot_warnings(
        script, "", max_rounds=1, effect_state=effect, repair_diag=diag, audit_issues=list(audit), retry_state=retry,
    )
    schedule = next(d for d in diag if d["kind"] == "repair_schedule")
    return after, schedule, diag, requests


def test_actual_entry_ranks_issue_identity_before_feedback(monkeypatch):
    script = {"shots": [_shot(i) for i in range(1, 7)]}
    raw = [Issue("a", "hard", "defect", shot_id=i, field_path="prompt").to_dict()
           for i in range(1, 7)]
    # One independent blocker on a different field has a vote; echoes don't.
    raw += [Issue("a", "visual_risk", "local defect", shot_id=6, field_path="ff_desc").to_dict()]
    advisory = Issue("advice", "advisory", "model note", shot_id=5)
    for echo in (False, True):
        record = deepcopy(raw)
        if echo:
            record.extend(dict(r, message="reworded") for r in raw)
            record.append(Issue("style", "warning", "optional", shot_id=5).to_dict())
        monkeypatch.setattr(rr._msc, "_collect_repair_warnings", lambda *_:
                            {"issues": record, "shots": {"shot_5": ["line"] * (100 if echo else 1)}})
        _, schedule, _, _ = _run(monkeypatch, script, [], audit=[advisory])
        assert schedule["picked"] == ["shot_1", "shot_2", "shot_3", "shot_4"]


def test_actual_entry_keeps_partial_failure_until_local_inputs_change(monkeypatch):
    script = {"shots": [_shot(i, bad_tag="[BAD_A][BAD_B]" if i == 1 else "[BAD_A]")
                        for i in range(1, 7)]}
    def collect(s, *_):
        findings = _collect_by_tags(s)
        for rec in findings["issues"]:
            if rec["shot_id"] == "1":
                rec["related_shot_ids"] = ["5"]  # explicit dependency beyond neighboring cut
        return findings

    monkeypatch.setattr(rr._msc, "_collect_repair_warnings", collect)
    bad = dict(script["shots"][0], prompt="[NEW_HARD]")
    good = dict(script["shots"][2], prompt="Character now visible.")
    effect = {}
    after, schedule, diag, _ = _run(monkeypatch, script, [bad, good], effect=effect)
    assert "shot_1" in schedule["picked"]
    decision = next(d for d in diag if d["kind"] == "per_shot_commit")
    assert decision["accepted_targets"] == ["shot_3"] and decision["rejected_targets"] == ["shot_1"]
    assert compute_script_revision(script) != compute_script_revision(after)
    assert set(effect["failed_attempts"]) == {"shot_1"}

    _, schedule, _, _ = _run(monkeypatch, after, [], effect=effect)
    assert schedule["unchanged_failures"] == ["shot_1"]
    assert schedule["picked"] == ["shot_2", "shot_4", "shot_5", "shot_6"]
    for index in (1, 4):
        changed = deepcopy(after)
        changed["shots"][index]["lf_desc"] = "Relevant evidence changed."
        _, schedule, _, _ = _run(monkeypatch, changed, [], effect=effect)
        assert not schedule["unchanged_failures"]
        assert schedule["picked"][0] == "shot_1"


def test_budget_group_is_whole_and_unsent_is_not_a_failure(monkeypatch):
    script = {"shots": [_shot(i, bad_tag="[BAD_A]") for i in range(1, 5)]}
    monkeypatch.setattr(rr._msc, "_collect_repair_warnings", lambda s, *_: _collect_by_tags(s))
    issue = Issue("PROP_CONTINUITY", "visual_risk", "Two endpoints must agree.", shot_id=2,
                  repair_targets=[{"shot_id": str(i), "field_path": "prompt"} for i in (2, 3)],
                  related_shot_ids=["1"], repairable=True)
    monkeypatch.setattr(rt, "_REPAIR_MAX_REQUEST_BYTES", 25)
    monkeypatch.setattr(rt, "_REPAIR_FIXED_OVERHEAD_BYTES", 0)
    monkeypatch.setattr(rt, "_estimate_repair_target_bytes", lambda *_: 10)
    effect = {}
    attempted_unauthorized = dict(script["shots"][1], prompt="Outside writable scope.")
    after, schedule, diag, _ = _run(
        monkeypatch, script, [attempted_unauthorized], effect=effect, audit=[issue],
    )
    assert schedule["picked"] == ["shot_1", "shot_4"]
    assert schedule["budget_deferred"] == ["shot_2", "shot_3"]
    assert not effect["failed_attempts"]
    assert any(d.get("reason") == "rejected_by_validation" for d in diag)
    assert after == script
    monkeypatch.setattr(rt, "_REPAIR_MAX_REQUEST_BYTES", 40)
    good = dict(script["shots"][1], prompt="One side fixed.")
    bad = dict(script["shots"][2], prompt="[NEW_HARD]")
    echo = deepcopy(script["shots"][2])
    bookkeeping_only = dict(echo, timecode={"start": 80.0, "end": 85.0})
    for replacements in ([good], [good, echo], [good, bookkeeping_only], [good, bad]):
        after, schedule, diag, requests = _run(
            monkeypatch, script, replacements, effect=effect, audit=[issue],
        )
        assert set(schedule["picked"]) == {"shot_1", "shot_2", "shot_3", "shot_4"}
        assert after == script
        record = next(d for d in diag if d["kind"] == "per_shot_commit")
        assert record["groups"] == [["shot_2", "shot_3"]]
        assert not record["accepted_targets"]
        assert '"cut_context_read_only"' in requests[0].user_inputs[0]["content"]
    both = [good, dict(script["shots"][2], prompt="Other side fixed.")]
    after, _, diag, _ = _run(monkeypatch, script, both, effect=effect, audit=[issue])
    assert [s["prompt"] for s in after["shots"][1:3]] == [s["prompt"] for s in both]
    assert not effect["failed_attempts"]


def test_timing_repair_compares_shortfall_without_promoting_existing_advisory(monkeypatch):
    base = make_shot(windows=[make_window(start=1.0, end=1.5)], blocks=[])
    base["frame_layouts"] = {"ff": [], "lf": [], "kfs": []}
    base["keyframes"] = []
    base["duration"] = base["duration_sec"]
    base["prompt"] = "Original visual."
    script = make_script(shot=base)
    issue = Issue("speech_duration_over_shot_duration", "hard", "needs more speaking time",
                  shot_id=base["index"], field_path="duration_sec").to_dict()
    monkeypatch.setattr(rr._msc, "_collect_repair_warnings",
                        lambda s, *_: {"issues": [issue] if s["shots"][0]["duration_sec"]
                                       == base["duration_sec"] else []})
    _, planned = gate_problems(script)
    assert any(p["code"] == "speech_window_overflow_planned" for p in planned)
    assert not rejects(planned)
    half = deepcopy(base)
    half["duration"] = half["duration_sec"] = base["duration_sec"] + 0.5
    unchanged_gap, _, _, _ = _run(monkeypatch, script, [half])
    assert unchanged_gap["shots"][0]["duration_sec"] == half["duration_sec"]
    worse = deepcopy(half)
    worse["speech"]["windows"][0]["end_sec"] = 1.25
    rejected, _, diag, _ = _run(monkeypatch, script, [worse])
    assert rejected == script
    record = next(d for d in diag if d["kind"] == "per_shot_commit")
    assert record["per_shot"][f'shot_{base["index"]}']["reason"] == "speech_window_overflow_planned"
    full = deepcopy(half)
    full["speech"]["windows"][0]["end_sec"] = base["duration_sec"]
    accepted, _, _, _ = _run(monkeypatch, script, [full])
    assert accepted["shots"][0]["speech"] == full["speech"]
    before_exec, _ = gate_problems(script)
    after_exec, _ = gate_problems(accepted)
    assert before_exec["voices"]["D1"]["text"] == after_exec["voices"]["D1"]["text"]
    assert accepted["shots"][0]["duration_sec"] == full["duration_sec"]
    assert not [p for p in gate_problems(accepted)[1] if p["code"] == "speech_window_overflow_planned"]


def test_shape_correction_gets_its_slot_and_resolved_shot_stays_out(monkeypatch):
    from tests.step01_script_gen._repair_test_helpers import complete_shot

    script = {"shots": [_shot(i, bad_tag="[BAD_A]") for i in range(1, 7)]}
    shape = complete_shot(6)
    shape["prompt"] = "[BAD_A][BAD_B]"
    script["shots"][-1] = shape
    monkeypatch.setattr(rr._msc, "_collect_repair_warnings", lambda s, *_: _collect_by_tags(s))
    bad = deepcopy(shape)
    bad["frame_layouts"]["kfs"] = bad["frame_layouts"]["kfs"][:1]
    effect, retry = {}, {}

    after1, first, _, _ = _run(monkeypatch, script, [bad], effect=effect, retry=retry)
    assert after1 == script and "shot_6" in first["picked"]
    assert retry["correction_granted"] and retry["used_correction"]
    assert "shot_6" not in effect["failed_attempts"]

    # A conflicting failure entry already exists when the grant is consumed.
    original = rr._target_signatures
    def inject_old_failure(*args):
        signatures = original(*args)
        effect["failed_attempts"]["shot_6"] = signatures["shot_6"]
        return signatures
    fixed = dict(shape, prompt="Both visual blockers are corrected.")
    with monkeypatch.context() as mp:
        mp.setattr(rr, "_target_signatures", inject_old_failure)
        after2, second, diag, reqs = _run(mp, after1, [fixed], effect=effect, retry=retry)
    assert second["picked"][0] == "shot_6"
    assert second["correction_targets"] == ["shot_6"]
    assert "shot_6" not in second["unchanged_failures"]
    assert "本轮配对纠错目标：shot_6" in reqs[0].user_inputs[-1]["content"]
    transaction = next(d for d in diag if d["kind"] == "per_shot_commit")
    assert transaction["accepted_targets"] == ["shot_6"]
    assert compute_script_revision(after1) != compute_script_revision(after2)
    assert "shot_6" not in effect["failed_attempts"]

    after3, third, _, _ = _run(monkeypatch, after2, [], effect=effect, retry=retry)
    assert after3 == after2 and "shot_6" not in third["ranked"]
    assert not third["correction_targets"]


def test_unrelated_exclusive_group_cannot_take_a_corrective_slot():
    group = frozenset({"shot_2", "shot_3", "shot_4", "shot_5", "shot_6"})
    ranked = ["shot_1", *sorted(group), "shot_7"]
    args = dict(groups=[group], oversize=[], excluded=set(), limit=4, budget=None, estimate=lambda _: 0)
    picked, _, _ = rt._pack_repair_targets(ranked, **args)
    assert set(picked) == group
    picked, _, _ = rt._pack_repair_targets(ranked, **args, correct={"shot_1"})
    assert list(picked) == ["shot_1", "shot_7"]


def test_world_sources_at_send_are_read_only_and_do_not_change_scheduling(monkeypatch):
    from step01_script_gen.constraints import world_state
    from tests.step01_script_gen.test_world_state_replay import person, script, shot

    actor = person("旅客")
    placed = {"id": "crate", "state": "placed", "space_id": "skiff", "region_id": "bow"}
    doc = script(shot(1, [actor], [actor], props=[placed]),
                 shot(2, prev=1, full=True), shot(3, prev=2, full=True))
    # Scheduling diagnostics also record the real remaining wall-clock budget.
    # Freeze only that telemetry for the two otherwise identical runs.
    monkeypatch.setattr(rr._mrt, "_budget_left_sec", lambda: 1200.0)
    # Two targets share evidence, but the source is not itself a repair target.
    monkeypatch.setattr(rr._msc, "_collect_repair_warnings",
                        lambda s, *_: {"issues": world_state.replay_world_state(s)["findings"]})
    unauthorized = dict(doc["shots"][0], prompt="Outside writable scope.")
    with monkeypatch.context() as baseline:
        baseline.setattr(world_state, "summarize_world_state_sources", lambda *_: [])
        before, old_schedule, old_diag, [old_req] = _run(monkeypatch, doc, [unauthorized])
    after, schedule, diag, [req] = _run(monkeypatch, doc, [unauthorized])

    assert schedule == old_schedule
    assert schedule["picked"] == schedule["ranked"] == ["shot_2", "shot_3"]
    assert after == before == doc
    assert diag == old_diag
    assert any(d.get("reason") == "rejected_by_validation" for d in diag)
    assert req.user_inputs[1] == old_req.user_inputs[1]
    header = "\n\n## 状态来源（只读，不扩大写权）\n"
    for new, old in ((req.user_inputs[0]["content"], old_req.user_inputs[0]["content"]),
                     (req.user_prompt, old_req.user_prompt)):
        body, sep, snapshot = new.partition(header)
        assert sep and body == old
        rows = json.loads(snapshot)
        assert len(rows) == 2
        assert {row["实体"] for row in rows} == {"人物：旅客", "道具：crate"}
        assert all(row["最后显式确认"] == "1/lf" and row["继承待核帧"] == ["2/ff", "3/ff"]
                   for row in rows)


def test_world_sources_not_computed_for_unselected_or_nonblocking_records(monkeypatch):
    from step01_script_gen.constraints import world_state

    doc = {"shots": [_shot(i) for i in range(1, 6)]}
    raw = [Issue("defect", "hard", "local defect", shot_id=i, field_path=path).to_dict()
           for i in range(1, 5) for path in ("prompt", "lf_desc")]
    monkeypatch.setattr(rr._msc, "_collect_repair_warnings", lambda *_: {"issues": raw})
    _, schedule, _, [old_req] = _run(monkeypatch, doc, [])
    assert schedule["picked"] == ["shot_1", "shot_2", "shot_3", "shot_4"]
    monkeypatch.setattr(world_state, "summarize_world_state_sources",
                        lambda *_: pytest.fail("trace ran without a selected world-state blocker"))
    raw.extend(Issue("world_visible_person_missing", severity, "not eligible", shot_id=i,
                     field_path="frame_layouts.ff", frame_id="ff", entity_id="旅客").to_dict()
               for i, severity in ((5, "hard"), (1, "advisory")))
    # This additional advisory may have other prompt effects; none may come from state sources.
    _, schedule, _, [req] = _run(monkeypatch, doc, [])
    assert schedule["picked"] == ["shot_1", "shot_2", "shot_3", "shot_4"]
    assert "状态来源（只读" not in req.user_prompt
    assert "状态来源（只读" not in req.user_inputs[0]["content"]
    del raw[-2:]
    _, _, _, [no_source] = _run(monkeypatch, doc, [])
    assert no_source.user_prompt == old_req.user_prompt
    assert no_source.user_inputs == old_req.user_inputs


def test_scheduling_weights_each_root_once_and_prioritizes_speech():
    from step01_script_gen.orchestrator import repair_targets as targets

    records = {"shot_12": {("spatial_support_missing", "12", str(i), "extra", "support")
                           for i in range(5)},
               "shot_3": {("speech_mouth_conflict", "3", "", "actor", "speech.windows")}}
    counts, executable = targets.repair_scheduling_weights(records)
    assert counts == {"shot_12": 1, "shot_3": 1}
    assert list(targets._pick_repair_targets(records, counts, 2, executable=executable)) == ["shot_3", "shot_12"]


def test_speech_timing_updates_scope_and_fit():
    from step01_script_gen.orchestrator import repair_apply as app
    from step01_script_gen.orchestrator import repair_accept as accept

    shot = make_shot(windows=[make_window(start=1.0, end=5.0)])
    shot["duration"] = shot["duration_sec"]
    shot["frame_layouts"] = {"ff": [], "lf": [], "kfs": []}
    script = make_script(shot=shot)
    tid = f"shot_{shot['index']}"
    modes = {tid: "speech_timing"}
    windows = deepcopy(shot["speech"]["windows"])
    windows[0].update(start_sec=3.0, end_sec=8.0)
    update = {"shot_id": str(shot["index"]), "updates": {"speech.windows": windows, "duration_sec": 8.5}}
    rows, _, bad = app.prepare_narrow_replacements([update], script, {tid: shot}, modes, set(), {})
    assert rows and not bad
    result, n, bad = app._apply_shot_replacements(script, rows, narrow_modes=modes)
    assert n == 1 and not bad
    assert result["shots"][0]["duration"] == shot["duration"]
    assert result["shots"][0]["duration_sec"] == 8.5
    assert result["shots"][0]["speech"]["mouth_blocks"] == shot["speech"]["mouth_blocks"]
    assert not rejects(gate_problems(result)[1])
    for bad_field in ({"speech.mouth_blocks": []}, {"duration": 9.0},
                      {"duration_sec": 100}, {"duration_sec": True}, {"prompt": "unrelated"}):
        rows, _, bad = app.prepare_narrow_replacements(
            [dict(update, updates=bad_field)], script, {tid: shot}, modes, set(), {})
        assert not rows and bad
    short = deepcopy(shot)
    short["speech"]["windows"][0].update(start_sec=3.0, end_sec=3.5)
    decision = accept.evaluate_per_shot_commit(script, make_script(shot=short), [tid],
                                              collect_fn=lambda _: {"issues": []})
    row = decision["per_shot"][tid]
    assert row["reason"] == "speech_window_overflow_planned"
    assert any(v["declared_sec"] > v["window_sec"] == 0.5 for v in row["speech_fit"])


@pytest.mark.parametrize("extra_field", [False, True])
def test_speech_duration_shift_does_not_mark_unreturned_shots_as_applied(monkeypatch, extra_field):
    from step01_script_gen.timecode import timeline_consistency_errors, write_timeline_from_durations

    first = make_shot(duration=6.0, windows=[make_window(start=1.0, end=5.0)])
    first["frame_layouts"] = {"ff": [], "lf": [], "kfs": []}
    doc = make_script(shot=first)
    doc["shots"].extend(_shot(i, bad_tag="[BAD_A]") for i in (6, 7, 8))
    write_timeline_from_durations(doc)

    def collect(candidate, *_):
        state = _collect_by_tags(candidate)
        if rejects(gate_problems(candidate)[1]):
            state["issues"].append(Issue("speech_mouth_conflict", "hard", "Mouth action overlaps dialogue",
                                         shot_id=5, field_path="speech.windows").to_dict())
        return state

    windows = deepcopy(first["speech"]["windows"])
    windows[0].update(start_sec=3.0, end_sec=8.0)
    reply = {"shot_replacements": [{"shot_id": "5", "updates": {
        "speech.windows": windows, "duration_sec": 8.5,
    }}]}
    if extra_field:
        reply["extra"] = []
    monkeypatch.setattr(rr._msc, "_collect_repair_warnings", collect)
    monkeypatch.setattr(rr._mrt, "create_service", lambda *_: SimpleNamespace(
        generate=lambda _: SimpleNamespace(success=True, text=json.dumps(reply), usage={}),
    ))
    effect, diag = {}, []
    out = rr._repair_shot_warnings(doc, "", max_rounds=1, effect_state=effect, repair_diag=diag)
    schedule = next(row for row in diag if row["kind"] == "repair_schedule")
    assert schedule["picked"] == ["shot_5", "shot_6", "shot_7", "shot_8"]
    if extra_field:
        error = next(row for row in diag if row["kind"] == "patch_unusable")
        assert error["reason"] == "invalid_structure"
        assert error["detail"] == "unauthorized top-level field beside preserve_untouched updates"
        assert out == doc
        return
    decision = next(row for row in diag if row["kind"] == "per_shot_commit")
    assert set(decision["per_shot"]) == {"shot_5"}
    assert decision["accepted_targets"] == ["shot_5"]
    assert not effect["failed_attempts"]
    for before, after in zip(doc["shots"][1:], out["shots"][1:]):
        assert after["timecode"] == {key: value + 2.5 for key, value in before["timecode"].items()}
        assert {k: v for k, v in after.items() if k != "timecode"} == {
            k: v for k, v in before.items() if k != "timecode"
        }
    assert out["total_duration"] == doc["total_duration"] + 2.5
    assert not timeline_consistency_errors(out)


def test_only_declared_windows_replace_the_legacy_duration_check():
    from step01_script_gen.quality_issues import _speech_duration_issues
    from tests.shared.test_speech_execution import make_plan

    body = "桥已经修好了，我们现在可以过河了。"
    shot = make_shot(segment="甲道：" + body, duration=4.0, blocks=[],
                     windows=[make_window(span=(0, len(body)), start=0, end=4)])
    doc = make_script(shot=shot, plan=make_plan(text=body))
    assert not rejects(gate_problems(doc)[1])
    assert not _speech_duration_issues(doc, shot, shot["index"])
    assert _speech_duration_issues({}, shot, shot["index"])[0].code == "speech_duration_over_shot_duration"
    shot["speech"]["windows"] = []
    assert _speech_duration_issues(doc, shot, shot["index"])
    assert rejects(gate_problems(doc)[1])


def test_speech_timing_budget_is_shared_and_excludes_hook_and_stale_alias(monkeypatch):
    from shared import config
    from step01_script_gen.orchestrator import repair_apply as app, repair_prompt
    from step01_script_gen.timecode import write_timeline_from_durations

    monkeypatch.setattr(config, "DURATION_MAX_SEC", 15.0)
    first = make_shot(index=1, duration=6, windows=[make_window(start=1, end=5)])
    first.update(duration=80, frame_layouts={"ff": [], "lf": [], "kfs": []})
    doc = make_script(shot=first)
    doc.update(total_duration=90, hook={"duration_sec": 4})
    second = deepcopy(first)
    second.update(index=2, duration=6, speech={}, plan_refs={}, narration_segment="")
    doc["shots"].append(second)
    shots = {"shot_1": first, "shot_2": second}
    modes = dict.fromkeys(shots, "speech_timing")
    fact = repair_prompt.speech_timing_context(doc, modes)["shot_1"][0]
    assert fact["chapter_remaining_sec"] == 3 and fact["max_duration_sec"] == 9
    assert 0.5 < fact["declared_sec"] < 3
    row = {"shot_id": "1", "updates": {"speech.windows": [make_window()], "duration_sec": 8}}
    other = {"shot_id": "2", "updates": {"duration_sec": 8}}
    over = dict(row, updates={"duration_sec": 9.01})
    assert app.prepare_narrow_replacements([over], doc, shots, modes, {}, {})[2]
    result, count, bad = app._apply_shot_replacements(doc, [row, other], narrow_modes=modes)
    assert count == 1 and [r["id"] for r in bad] == ["shot_2"]
    write_timeline_from_durations(result)
    assert result["total_duration"] == 18 and doc["total_duration"] == 90
    other["updates"]["duration_sec"] = 7
    result, count, bad = app._apply_shot_replacements(doc, [other, row], narrow_modes=modes)
    assert count == 2 and not bad
    write_timeline_from_durations(result)
    assert result["total_duration"] == 19


def test_mouth_fix_may_keep_but_not_worsen_a_preexisting_fit_gap():
    from step01_script_gen.orchestrator.repair_accept import evaluate_per_shot_commit

    before = make_script(shot=make_shot(windows=[make_window(start=1, end=2)]))
    assert {p["code"] for p in rejects(gate_problems(before)[1])} == {"speech_mouth_conflict"}
    for end, expected in ((4.0, True), (4.2, True), (3.5, False)):
        after = deepcopy(before)
        after["shots"][0]["speech"]["windows"][0].update(start_sec=3, end_sec=end)
        assert not rejects(gate_problems(after)[1])
        verdict = evaluate_per_shot_commit(
            before, after, ["shot_5"],
            collect_fn=lambda doc: {"issues": [Issue("speech_mouth_conflict", "visual_risk",
                                                       "overlap", shot_id=5).to_dict()]
                                     if rejects(gate_problems(doc)[1]) else []},
        )
        assert verdict["accepted"] is expected
        if not expected:
            assert verdict["script"] == before
            assert verdict["per_shot"]["shot_5"]["reason"] == "speech_window_overflow_planned"
