"""Native commit and WP8 transaction coverage, using only synthetic fixtures."""
from copy import deepcopy
from io import BytesIO
import json
from types import SimpleNamespace

import pytest

from _text_gen.config import config
from shared import outbound_guard, step01_checkpoint
from shared.spatial_contract import verified_spatial_transition_indexes
from step01_script_gen.constraints import world_state as ws
from step01_script_gen.orchestrator import commit, local_contract_repair as local, repair_accept, repair_round, repair_targets, runtime
from step01_script_gen.orchestrator.repair_prompt import _LOCAL_EXIT_EXAMPLE, build_local_contract_turns


def _actor(name, where="v1"):
    return {"name": name, "on_screen": True, "presence": "present", "support": {"id": where}}


def _shot(i, who, *, where="v1", prev=None, kfs=()):
    edge = {"mode": "continuous", "prev_shot": prev} if prev else {}
    def buckets(v):
        return dict(ff=deepcopy(v), lf=deepcopy(v), kfs=[deepcopy(v) for _ in kfs])

    return dict(index=i, duration=6.0, duration_sec=6.0, spatial_continuity=edge,
                keyframes=[{"t_sec": t, "desc": "观察进展"} for t in kfs],
                motion_desc="前2秒：开始动作；2-4秒：人物移动；4秒后：稳定",
                frame_layouts=buckets(who), frame_coverage=buckets({"coverage": "full", "space_id": where}),
                frame_assets=buckets([where]), frame_prop_states=buckets([]))


def _draft(*shots):
    return {"shots": list(shots), "spatial_contract": {"version": 1, "spaces": [
        {"id": "v1", "kind": "vehicle"}, {"id": "a1", "kind": "area"},
    ]}}


def _gap():
    s = _draft(_shot(1, [_actor("甲")]), _shot(2, [_actor("甲")], prev=1, kfs=(1, 3, 5)))
    shot = s["shots"][1]
    updates = {}
    for f in ("frame_assets", "frame_coverage", "frame_prop_states"):
        updates[f + ".kfs"] = deepcopy(shot[f]["kfs"])
        shot[f]["kfs"].pop()
    return s, dict(shot_id="2", updates=updates)


@pytest.fixture
def setup(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "PROVIDER", "agent_plan")
    monkeypatch.setattr(config, "AGENT_PLAN_API_KEY", "offline-stub")
    monkeypatch.setattr(config, "AGENT_PLAN_TEXT_BASE_URL", "https://opencode.ai/inference/go/openai/v1")
    monkeypatch.setattr(repair_targets, "resolve_repair_channel", lambda: ("agent_plan", "deepseek-v4.1-flash"))
    monkeypatch.setattr(runtime, "_action_budget_admission", lambda *a: {"allowed": True})
    monkeypatch.setattr(runtime, "CHAPTER_DIR", tmp_path)
    monkeypatch.setattr(runtime, "OUTPUT_FILE", tmp_path / "script_result.json")
    calls = []

    def respond(*replacements):
        def generate(req):
            calls.append(req)
            return SimpleNamespace(success=True, text=json.dumps({"shot_replacements": replacements}))
        monkeypatch.setattr(runtime, "create_service", lambda *_: SimpleNamespace(generate=generate))
    respond()
    return calls, respond


def _recover(s):
    return local.recover(s, "", ws.generated_world_state_findings(s))


def test_complete_buckets_before_cp2(monkeypatch, setup):
    calls, respond = setup
    script, edit = _gap()
    original = deepcopy(script)
    respond(edit)

    class ReachedCP2(BaseException):
        pass

    def at_checkpoint(_, stage, *, script, **kw):
        assert stage == step01_checkpoint.CP2_CANDIDATE_GENERATED
        assert not ws.generated_world_state_findings(script)
        assert script["shots"][1]["frame_assets"]["kfs"][-1] == ["v1"]
        raise ReachedCP2

    monkeypatch.setattr(step01_checkpoint, "write", at_checkpoint)
    with pytest.raises(ReachedCP2):
        commit._commit_step01_outputs(script, "", require_world_state=True)
    assert script == original and len(calls) == 1
    content = calls[0].user_inputs[0]["content"]
    assert "world_generation_coverage_missing" in content
    context, _ = json.JSONDecoder().raw_decode(content.split("\n", 1)[1])
    assert [sp["id"] for sp in context["evidence_read_only"]["registered_spaces_read_only"]] == ["v1"]


@pytest.mark.parametrize("bad", ["out_of_bounds", "retime", "nested_registry"])
def test_reject_non_edit_and_unauthorized_change(setup, monkeypatch, bad):
    calls, respond = setup
    s, edit = _gap()
    if bad == "out_of_bounds":
        edit["updates"] = {f + ".2": v[2] for f, v in edit["updates"].items()}
    elif bad == "retime":
        edit["updates"]["keyframes.2.t_sec"] = 5.5
    else:
        edit["updates"]["spatial_contract"] = {}
    diagnostics = []
    original = repair_round._repair_shot_warnings
    monkeypatch.setattr(repair_round, "_repair_shot_warnings",
                        lambda *a, **kw: original(*a, repair_diag=diagnostics, **kw))
    respond(edit)
    assert _recover(s) is None and len(calls) == 1
    assert len(ws.generated_world_state_findings(s)) == 3
    if bad == "out_of_bounds":
        assert diagnostics[-1]["reason"] == "rejected_by_validation"


def test_carry_requires_verified_upstream_exit(setup, monkeypatch):
    calls, respond = setup
    a, b = _actor("甲"), _actor("乙")
    origin = _shot(1, [a, b])
    origin["frame_layouts"]["lf"][1] = {"name": "乙", "on_screen": False, "presence": "absent"}
    origin["lf_desc"] = "乙明确离开平台，甲留在原地"
    cut = _shot(2, [_actor("丙", "a1")], where="a1")
    cut["spatial_continuity"] = {"mode": "reset", "basis": "切到另一处"}
    s = _draft(origin, cut, _shot(3, [a], prev=2))
    edge = dict(shot_id="3", updates={"spatial_continuity.prev_shot": 1})
    exit_ = dict(shot_id="1", updates={"spatial_transitions": [
        {"name": "乙", "from": "v1", "to": "absent", "start": "ff", "end": "lf", "event": origin["lf_desc"]},
    ]})
    wrong = deepcopy(s)
    wrong["shots"][-1]["spatial_continuity"]["prev_shot"] = 1
    decision = repair_accept.evaluate_per_shot_commit(
        s, wrong, ["shot_3"], collect_fn=lambda draft: local._collect(draft, ""))
    assert decision["per_shot"]["shot_3"]["reason"].startswith("new_blocking:")
    diagnostics = []
    actual = repair_round._repair_shot_warnings
    monkeypatch.setattr(repair_round, "_repair_shot_warnings",
                        lambda *a, **kw: actual(*a, repair_diag=diagnostics, **kw))
    respond(edge)
    assert _recover(s) is None  # No partial group, even though the edge itself is corrected.
    assert diagnostics[-1]["reason"] == "local_contract_scope"
    missing_event = deepcopy(exit_)
    del missing_event["updates"]["spatial_transitions"][0]["event"]
    respond(edge, missing_event)
    assert _recover(s) is None
    assert diagnostics[-1]["reason"] == "local_contract_scope"
    respond(edge, exit_)
    healed = _recover(s)
    assert healed and not ws.generated_world_state_findings(healed) and len(calls) == 3
    assert "仅内存：空间闭包预检占位" not in calls[0].user_inputs[0]["content"]
    assert verified_spatial_transition_indexes(healed)[1] == {0}
    assert not any(r["code"] == "world_visible_person_missing" for r in ws.replay_world_state(healed)["findings"])


def test_unclosed_edge_does_not_send_or_write_cp2(setup, monkeypatch):
    calls, respond = setup
    origin = _shot(1, [_actor("甲"), _actor("乙")])
    cut = _shot(2, [_actor("丙", "a1")], where="a1")
    cut["spatial_continuity"] = {"mode": "reset", "basis": "切到另一处"}
    script = _draft(origin, cut, _shot(3, [_actor("甲")], prev=2), _shot(4, [_actor("甲")], prev=3))
    original = deepcopy(script)
    scope = local._scope(script, ws.generated_world_state_findings(script))
    assert scope.targets == {"shot_3"} and not scope.departures
    probe = deepcopy(script)
    probe["shots"][2]["spatial_continuity"]["prev_shot"] = 1
    assert not ws.generated_world_state_findings(probe)
    assert any(r["shot_id"] == 4 and r["code"] == "world_visible_person_missing"
               for r in ws.replay_world_state(probe)["findings"])

    respond({"shot_id": "3", "updates": {"spatial_continuity.prev_shot": 1}})
    monkeypatch.setattr(step01_checkpoint, "write", lambda *a, **kw: pytest.fail("unclosed CP2"))
    saved, summary = commit._commit_step01_outputs(script, "", require_world_state=True)
    assert not calls and script == original and saved == original
    assert summary["repair_outcome"] == "world_generation_contract_incomplete"


def test_prompt_demonstrates_verified_nonempty_exit():
    replacement = _LOCAL_EXIT_EXAMPLE["shot_replacements"][-1]
    events = replacement["updates"]["spatial_transitions"]
    event, = events
    space, region = event["from"].split(":")
    row = _actor(event["name"], space)
    row["support"]["region_id"] = region
    sid = int(replacement["shot_id"])
    shot = _shot(sid, [row], where=space, kfs=(2,))
    shot["frame_layouts"]["lf"] = [
        {"name": event["name"], "on_screen": False, "presence": "absent"},
    ]
    shot["spatial_transitions"] = deepcopy(events)
    script = _draft(shot)
    script["spatial_contract"]["spaces"] = [
        {"id": space, "kind": "vehicle", "regions": [{"id": region}]},
    ]
    assert verified_spatial_transition_indexes(script)[sid] == {0}
    assert not ws.replay_world_state(script)["findings"]
    _, instructions = build_local_contract_turns({}, [], {}, {})
    assert json.dumps(_LOCAL_EXIT_EXAMPLE, ensure_ascii=False, separators=(",", ":")) in instructions
    assert "空间承接声明" not in instructions
    del shot["spatial_transitions"][0]["event"]
    assert not verified_spatial_transition_indexes(script)
    assert any(f["code"] == "world_departure_unverified" for f in ws.replay_world_state(script)["findings"])


def test_spatial_continuity_instructions_target_predecessor_only():
    shot = {"index": 11, "spatial_continuity": {"mode": "continuous", "prev_shot": 10}}
    evidence = {
        "fields": {"11": {"spatial_continuity": []}},
        "predecessors": {"11": 9},
        "findings": [],
        "registered_spaces_read_only": [],
        "departures": [],
    }
    _, instructions = build_local_contract_turns({"shot_11": shot}, ["shot_11"], {}, evidence)
    assert "predecessors 已指定" in instructions and "镜 11 的 prev_shot=9" in instructions
    assert '{"shot_replacements":[{"shot_id":"11","updates":{"spatial_continuity":{"mode":"continuous","prev_shot":9}}}]}' in instructions
    assert "禁止附加 space_id/regions/note 等任何额外字段" in instructions
    assert json.dumps(_LOCAL_EXIT_EXAMPLE, ensure_ascii=False, separators=(",", ":")) in instructions


def _edge_chain():
    cut = _shot(2, [_actor("甲", "a1")], where="a1")
    cut["spatial_continuity"] = {"mode": "reset", "basis": "由船上切至岸上"}
    return _draft(_shot(1, [_actor("甲")]), cut, _shot(3, [_actor("甲")], prev=2))


@pytest.mark.parametrize("updates, accepted", [
    ({"spatial_continuity": {"mode": "continuous", "prev_shot": 1}}, True),
    ({"spatial_continuity": {"mode": "continuous", "prev_shot": 2}}, False),
    ({"spatial_continuity": {"mode": "continuous", "prev_shot": 1, "note": "承接镜 1"}}, False),
])
def test_spatial_continuity_repair_requires_exact_predecessor(setup, updates, accepted):
    calls, respond = setup
    script = _edge_chain()
    assert [f["code"] for f in ws.generated_world_state_findings(script)] == ["world_generation_edge_missing"]
    respond({"shot_id": "3", "updates": updates})
    healed = _recover(script)
    assert (healed is not None) is accepted, updates
    assert len(calls) == 1
    instructions = calls[0].user_inputs[1]["content"]
    assert "镜 3 的 prev_shot=1" in instructions
    if accepted:
        assert healed["shots"][2]["spatial_continuity"] == {"mode": "continuous", "prev_shot": 1}
        assert not ws.generated_world_state_findings(healed)


@pytest.mark.parametrize("bad", ["legacy", "many_edges", "missing_root", "short_budget"])
def test_ineligible_has_no_provider_or_cp2(setup, monkeypatch, bad):
    calls, _ = setup
    s, _ = _gap()
    if bad == "legacy":
        s.pop("spatial_contract")
    elif bad == "many_edges":
        s = _draft(*[_shot(i, [_actor("甲")]) for i in range(1, 7)])
    elif bad == "missing_root":
        s["shots"][0]["frame_assets"]["ff"].append("missing")
    g = outbound_guard.OutboundGuard(total_attempts=2)
    if bad == "short_budget":
        g.charge("generate")
    monkeypatch.setattr(step01_checkpoint, "write", lambda *a, **kw: pytest.fail("bad CP2"))
    saved = outbound_guard.install(g)
    try:
        output, summary = commit._commit_step01_outputs(s, "", require_world_state=True)
    finally:
        outbound_guard.install(saved)
    assert not calls and output == s and summary["repair_outcome"] == "world_generation_contract_incomplete"


def test_failed_provider_attempt_is_not_retried(setup, monkeypatch):
    import requests
    from _text_gen import agent_plan_provider, service

    # Validation is a classmethod; the provider also reads the config instance.
    monkeypatch.setattr(type(agent_plan_provider.config), "AGENT_PLAN_API_KEY", "offline-stub")
    monkeypatch.setattr(agent_plan_provider.config, "AGENT_PLAN_API_KEY", "offline-stub")
    monkeypatch.setattr(agent_plan_provider.config, "AGENT_PLAN_TEXT_BASE_URL",
                        "https://opencode.ai/inference/go/openai/v1")
    attempts = []

    def offline_post(_self, req, **kwargs):
        attempts.append(req.url)
        result = requests.Response()
        result.status_code = 503
        result.raw = BytesIO(b'{"error":{"message":"offline injected 503"}}')
        return result

    monkeypatch.setattr(runtime, "create_service", lambda *_: service._LedgeredService(
        agent_plan_provider.AgentPlanTextService(), "agent_plan"))
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", offline_post)
    s, _ = _gap()
    assert _recover(s) is None and len(attempts) == 1
