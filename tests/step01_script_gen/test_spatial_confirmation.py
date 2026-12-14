"""Anonymous offline controls for 30j A-only, independent of the main pipeline."""
from copy import deepcopy
import json

import pytest

from _text_gen.agent_plan_provider import preview_wire
from step01_script_gen.constraints.world_state import replay_world_state
from step01_script_gen.spatial_confirmation_compile import compile_confirmation
from step01_script_gen.spatial_confirmation_input import build_packet, build_request
from step01_script_gen.spatial_ledger_compile import LedgerError


@pytest.fixture(autouse=True)
def fragments_are_not_whole_stories(monkeypatch):
    monkeypatch.setattr("step01_script_gen.spatial_ledger_accept._quality",
                        lambda *_a: {"checker_failed": False, "hard": [], "visual_risk": []})


def _bucket(first, last=None):
    return {"ff": deepcopy(first), "lf": deepcopy(first if last is None else last), "kfs": []}


def _actor(name="甲", present=True):
    if not present:
        return {"name": name, "presence": "absent", "on_screen": False}
    return {"name": name, "presence": "present", "on_screen": True, "support": {"id": "v", "region_id": "a"}}


def _shot(index, head, tail=None, *, text="平台上复核位置。", end=None, scene="台面"):
    return {"index": index, "scene": scene, "location": scene, "keyframes": [],
            "frame_layouts": _bucket(head, tail),
            "frame_assets": _bucket(["v"]), "frame_coverage": _bucket({"coverage": "full", "space_id": "v"}),
            "frame_prop_states": _bucket([]), "spatial_transitions": [],
            "ff_desc": text, "lf_desc": text if end is None else end}


def _script(*parts):
    return {"spatial_contract": {"version": 1, "spaces": [
                {"id": "v", "name": "平台", "kind": "vehicle", "regions": [{"id": "a", "name": "台面"}]}]},
            "shots": list(parts), "props": [{"id": "p1", "name": "夹具"}]}


def _encode(packet, answers):
    return json.dumps({"request_id": packet["request_id"], "answers": answers}, ensure_ascii=False)


def _choice(q, mode="continuous"):
    return {"question": q["question"], "choice": mode,
            "refs": q["continuous"] if mode == "continuous" else [q["reset"]]}


def _exit_script():
    a = _shot(1, [_actor()])
    b = _shot(2, [_actor()], [_actor(present=False)],
              text="甲携夹具站在平台上。", end="甲走下平台，夹具断裂后留在台面。")
    b["frame_prop_states"] = _bucket([{"id": "p1", "state": "held", "holder": "甲"}],
                                             [{"id": "p1", "state": "lost"}])
    b["spatial_transitions"] = [{"name": "甲", "start": "ff", "end": "lf",
                                 "from": "v:a", "to": "v:a", "event": "甲走下平台"}]
    return _script(a, b)


def _witness():
    return {"shot": 2, "frame": "lf", "prop": "p1", "state": "altered"}


def _exit_answers(packet):
    j, = packet["joins"]
    t, = packet["moves"]
    choice, = t["options"]
    opts = choice["props"].get("p1", {}).get("options", {})
    ref = next(iter(opts), choice["refs"][-1])
    return [_choice(j), {"question": t["question"], "choice": choice["option"],
                         "refs": choice["refs"], "terminals": {"p1": ref}}]


def test_exit_joint_confirmation_keeps_bound_altered_prop_and_never_mutates_input():
    source = _exit_script()
    original = deepcopy(source)
    packet, _ = build_packet(source, terminal_witnesses=[_witness()])
    assert packet["moves"][0]["related_joins"] == ["J2"]
    result = compile_confirmation(source, _encode(packet, _exit_answers(packet)), terminal_witnesses=[_witness()])
    assert result.status == "applicable", result.diagnostics
    assert source == original and result.candidate is not source
    assert result.diagnostics["added"] == [] and result.diagnostics["targets"] == [2]
    tail = replay_world_state(result.candidate)["shots"]["2"]["lf"]
    assert not tail["people"] and tail["props"]["p1"]["state"] == "altered"
    assert result.candidate["shots"][1]["spatial_transitions"][0]["to"] == "absent"
    assert result.candidate["props"] == source["props"]
    payload, wire = preview_wire(build_request(packet), model="deepseek-v4.1-flash",
                                base_url="https://opencode.ai/inference/go/openai/v1")
    assert not payload.get("stream", False)
    assert json.loads(wire)["response_format"] == {"type": "json_object"}


@pytest.mark.parametrize("mutation", ["limb_unresolved", "chain_yes", "duplicate", "wrong_ref", "quoted",
                                     "lost_for_altered", "terminal_missing", "stale"])
def test_unresolved_unlisted_and_unproven_answers_cannot_publish(mutation):
    source = _exit_script()
    original = deepcopy(source)
    packet, _ = build_packet(source, terminal_witnesses=[_witness()])
    result = _exit_answers(packet)
    if mutation == "limb_unresolved":
        result[-1] = {"question": result[-1]["question"], "choice": "unresolved"}
    if mutation == "chain_yes":
        result = "continuous"
    if mutation == "duplicate":
        result[1] = result[0]
    if mutation == "wrong_ref":
        result[0]["refs"] = result[1]["refs"]
    if mutation == "quoted":
        result[0]["refs"] = [source["shots"][0]["ff_desc"]]
    if mutation == "lost_for_altered":
        result[1]["terminals"]["p1"] = "lost"
    if mutation == "terminal_missing":
        result[1]["terminals"].clear()
    if mutation == "stale":
        source["shots"][0]["ff_desc"] += "改过。"
        original = deepcopy(source)
    outcome = compile_confirmation(source, _encode(packet, result), terminal_witnesses=[_witness()])
    assert outcome.status == "diagnostic_only" and outcome.candidate is None
    assert source == original


@pytest.mark.parametrize("registered", [True, False])
def test_old_lost_row_does_not_authorize_a_terminal_and_unbound_id_hard_stops(registered):
    source = _exit_script()
    if not registered:
        source["props"] = ["夹具"]  # the same display name is not a physical ID
    packet, _ = build_packet(source)
    r = compile_confirmation(source, _encode(packet, _exit_answers(packet)))
    assert r.candidate is None
    assert ("independently confirmed" if registered else "unbound terminal prop ID") in r.diagnostics["reason"]
    if not registered:
        with pytest.raises(LedgerError, match="unbound prop"):
            build_packet(source, terminal_witnesses=[_witness()])


def test_proposed_join_cannot_smuggle_in_unreviewed_inherited_prop():
    source = _exit_script()
    source["shots"][1]["location"] = "另一侧"
    source["props"].append({"id": "p2", "name": "压片"})
    source["shots"][0]["frame_prop_states"] = _bucket([{"id": "p2", "state": "held", "holder": "甲"}])
    packet, _ = build_packet(source, terminal_witnesses=[_witness()])
    result = compile_confirmation(source, _encode(packet, _exit_answers(packet)), terminal_witnesses=[_witness()])
    assert result.candidate is None
    assert "different attached prop set" in result.diagnostics["reason"]


def test_explicit_flashback_and_return_require_independent_resets():
    source = _script(_shot(1, [_actor()], text="现在，甲在平台上。"),
                     _shot(2, [_actor("乙")], text="十年前的闪回，乙独自在相同平台上。"),
                     _shot(3, [_actor()], text="回到现在，甲仍在平台上。"))
    packet, _ = build_packet(source)
    assert len(packet["joins"]) == 2
    assert all(j["risk"] == "cross_boundary" and not j["continuous"] and j["reset"] for j in packet["joins"])
    blind = [_choice(j) for j in packet["joins"]]
    assert compile_confirmation(source, _encode(packet, blind)).candidate is None
    good = [_choice(j, "reset") for j in packet["joins"]]
    result = compile_confirmation(source, _encode(packet, good))
    assert result.candidate is not None, result.diagnostics
    replay = replay_world_state(result.candidate)["shots"]
    assert set(replay["2"]["lf"]["people"]) == {"乙"}
    assert set(replay["3"]["lf"]["people"]) == {"甲"}
    assert result.candidate["shots"][2]["spatial_continuity"]["basis"] == source["shots"][2]["ff_desc"]


def test_intercut_requires_its_specific_evidence_and_never_overwrites_an_authored_edge():
    gap = _shot(2, [], text="切到检修间，随后回到平台。")
    gap["frame_assets"] = _bucket([])
    gap["frame_coverage"] = _bucket({"coverage": "unknown"})
    source = _script(_shot(1, [_actor()]), gap, _shot(3, [_actor()]))
    packet, _ = build_packet(source)
    q, = packet["joins"]
    assert q["risk"] == "cross_boundary" and q["intercut"] == [2]
    bad = {**_choice(q), "refs": q["continuous"][:2]}
    assert compile_confirmation(source, _encode(packet, [bad])).candidate is None
    assert compile_confirmation(source, _encode(packet, [_choice(q)])).candidate is not None

    source["shots"][-1]["spatial_continuity"] = {"mode": "continuous", "prev_shot": 2}
    packet, _ = build_packet(source)
    assert not packet["joins"] and packet["holdouts"][0]["shot"] == 3
    original = deepcopy(source)
    assert compile_confirmation(source, _encode(packet, [])).candidate is None
    assert source == original


def test_native_added_hard_key_rolls_back_whole_transaction():
    source = _script(_shot(1, [_actor(), _actor("乙")]), _shot(2, [_actor()], scene="另一侧"))
    packet, _ = build_packet(source)
    result = compile_confirmation(source, _encode(packet, [_choice(packet["joins"][0])]))
    assert result.status == "diagnostic_only" and result.candidate is None
    assert any(row[0] == "world_visible_person_missing" for row in result.diagnostics["added"])


def test_existing_four_shot_limit_is_not_bypassed_by_batching():
    source = _script(*[_shot(i, [_actor()]) for i in range(1, 7)])
    packet, _ = build_packet(source)
    assert len(packet["joins"]) == 5
    r = compile_confirmation(source, _encode(packet, [_choice(j) for j in packet["joins"]]))
    assert r.candidate is None and "shot repair limit" in r.diagnostics["reason"]


def test_offscreen_person_is_not_proposed_as_departing():
    hidden = {**_actor(), "on_screen": False, "visibility_reason": "outside_frame"}
    source = _script(_shot(1, [_actor()], [hidden]))
    source["shots"][0]["frame_assets"]["lf"] = []
    source["shots"][0]["frame_coverage"]["lf"] = {"coverage": "unknown"}
    packet, _ = build_packet(source)
    assert not packet["moves"]



def test_scoped_join_keeps_exit_dependencies_even_when_the_exit_shot_was_not_seeded():
    source = _exit_script()
    source["shots"].append(_shot(3, []))
    w = [_witness()]
    packet, _ = build_packet(source, scope=[3], terminal_witnesses=w)
    assert {q["shot"] for q in packet["joins"]} == {2, 3}
    assert [q["shot"] for q in packet["moves"]] == [2]
    clipped = [_choice(q) for q in packet["joins"]]
    assert compile_confirmation(source, _encode(packet, clipped), scope=[3], terminal_witnesses=w).candidate is None
    assert compile_confirmation(source, _encode(packet, clipped), scope=[2, 3], terminal_witnesses=w).candidate is None



def test_lost_evidence_for_another_prop_does_not_admit_a_wrong_terminal():
    source = _exit_script()
    source["props"].append({"id": "p2", "name": "螺钉"})
    witness_other = {"shot": 2, "frame": "ff", "prop": "p2", "state": "lost"}
    source["shots"][1]["ff_desc"] += "螺钉已经遗失。"
    witnesses = [_witness(), witness_other]
    packet, _ = build_packet(source, terminal_witnesses=witnesses)
    answers = _exit_answers(packet)
    # Real evidence ID, but from the start and tied to a different physical instance.
    answers[-1]["terminals"]["p1"] = answers[-1]["refs"][0]
    r = compile_confirmation(source, _encode(packet, answers), terminal_witnesses=witnesses)
    assert r.candidate is None and "independently confirmed" in r.diagnostics["reason"]


def test_altered_cannot_revert_to_stale_lost_row_at_shot_tail():
    source = _exit_script()
    shot = source["shots"][1]
    shot["keyframes"] = [{"desc": shot["lf_desc"]}]
    for key in ("frame_coverage", "frame_assets", "frame_layouts", "frame_prop_states"):
        shot[key]["kfs"] = [deepcopy(shot[key]["lf"])]
    w = [{**_witness(), "frame": "kf0"}]
    packet, _ = build_packet(source, terminal_witnesses=w)
    r = compile_confirmation(source, _encode(packet, _exit_answers(packet)), terminal_witnesses=w)
    assert r.candidate is None
    assert "contradicted or lost" in r.diagnostics["reason"]



def test_verified_earlier_motion_does_not_hide_a_later_missing_exit():
    shot = _shot(1, [_actor()], [_actor(present=False)], end="甲走下平台。")
    source = _script(shot)
    source["spatial_contract"]["spaces"][0]["regions"].append({"id": "b", "name": "台边"})
    shot["keyframes"] = [{"desc": "甲已经从台面走到台边。"}]
    shot["frame_layouts"]["kfs"] = [[{**_actor(), "support": {"id": "v", "region_id": "b"}}]]
    for key in ("frame_assets", "frame_coverage", "frame_prop_states"):
        shot[key]["kfs"] = [deepcopy(shot[key]["ff"])]
    motion = {"name": "甲", "from": "v:a", "to": "v:b", "start": "ff", "end": "kf0", "event": "甲走到台边。"}
    shot["spatial_transitions"] = [motion]
    packet, _ = build_packet(source)
    question, = packet["moves"]
    option, = question["options"]
    assert question["index"] is None and option["start"] == "kf0" and option["to"] == "absent"
    answer = {"question": question["question"], "choice": option["option"],
              "refs": option["refs"], "terminals": {}}
    result = compile_confirmation(source, _encode(packet, [answer]))
    assert result.candidate is not None, result.diagnostics
    assert result.candidate["shots"][0]["spatial_transitions"][0] == motion
    assert len(result.candidate["shots"][0]["spatial_transitions"]) == 2
