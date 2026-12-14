"""Offline WP8 regressions at the repair request and acceptance boundary."""
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from shared.quality_gate import compute_script_revision
from step01_script_gen.orchestrator import repair_round as rr
from step01_script_gen.quality_issues import Issue, _time_of_day_issues
from tests.step01_script_gen._repair_test_helpers import complete_shot
from tests.step01_script_gen.test_repair_acceptance import _collect_by_tags, _shot


def _replace(shot, **changes):
    return {"shot_id": str(shot["index"]), "shot": {**deepcopy(shot), **changes}}


def _invoke(monkeypatch, script, reply, *, retry=None, effect=None, audit=(), rounds=1,
            novel="傍晚，旅客循路前行。渐入夜色，远处亮起窗口。"):
    diag, requests = [], []

    def generate(req):
        requests.append(req)
        return SimpleNamespace(success=True, text=json.dumps(reply, ensure_ascii=False), usage={})

    monkeypatch.setattr(rr._mrt, "create_service", lambda *_: SimpleNamespace(generate=generate))
    result = rr._repair_shot_warnings(
        script, novel, max_rounds=rounds, retry_state=retry, effect_state=effect,
        repair_diag=diag, audit_issues=list(audit),
    )
    return result, diag, requests


def _decision(diag):
    return next(row for row in diag if row.get("kind") == "per_shot_commit")


def _collect(script, _):
    return {"issues": [*_collect_by_tags(script)["issues"],
                       *(issue.to_dict() for issue in _time_of_day_issues(script))]}


def _with_timed_cut():
    script = {"shots": [_shot(i) for i in range(1, 5)], "props": [{"id": "case", "name": "匣盒"}]}
    for shot, tod in zip(script["shots"], ["dusk", "night", "night", "night"]):
        shot["time_of_day"] = tod
    night = script["shots"][1]
    script["chapter_outline"] = {"shot_beats": ["节拍：入夜｜原文依据：远处亮起窗口｜载体：画面"]}
    night.update(context_bridge="", narration_segment="", subtitle="", plan_refs={"beats": [1]},
                 frame_coverage={"ff": {"coverage": "unknown"}},
                 frame_assets={"ff": []}, frame_prop_states={"ff": []}, char_layout=[])
    return script


def test_first_rejection_sends_exact_feedback_and_reason_switch_cannot_refresh_budget(monkeypatch):
    def collector(script, _):
        out = _collect_by_tags(script)
        for rec in out["issues"]:
            if rec["code"] == "det_new_hard":
                rec.update(frame_id="kf0", entity_id="旅客", field_path="frame_layouts.kfs[0]",
                           message="旅客在镜外，但仍声明占据镜头内空间")
        return out

    monkeypatch.setattr(rr._msc, "_collect_repair_warnings", collector)
    base = complete_shot(1)
    base["prompt"] = "[BAD_A]"
    script = {"shots": [base]}
    retry, effect = {}, {}
    bad = {"shot_replacements": [_replace(base, prompt="[NEW_HARD]")]}
    after, diag, first = _invoke(monkeypatch, script, bad, retry=retry, effect=effect)
    assert after == script and len(first) == 1
    assert retry["correction_granted"] and retry["correction_targets"] == ["shot_1"]
    assert retry["excluded"] == []
    finding, = _decision(diag)["per_shot"]["shot_1"]["new_blocking_records"]
    assert finding["code"] == "det_new_hard"
    assert finding["frame_id"] == "kf0" and finding["entity_id"] == "旅客"

    invalid_shape = deepcopy(base["frame_layouts"])
    invalid_shape["kfs"] = invalid_shape["kfs"][:1]
    reply = {"shot_replacements": [_replace(base, frame_layouts=invalid_shape)]}
    after2, diag, second = _invoke(monkeypatch, after, reply, retry=retry, effect=effect)
    assert len(second) == 1 and after2 == script
    assert next(row for row in diag if row["kind"] == "repair_schedule")["correction_targets"] == ["shot_1"]
    for prompt in (second[0].user_prompt, second[0].user_inputs[-1]["content"]):
        for text in ("det_new_hard", "kf0", "旅客", "frame_layouts.kfs[0]", finding["message"]):
            assert text in prompt
    assert retry["terminal"] and retry["stop_reason"] == "retry_exhausted"
    assert not retry["correction_granted"]
    assert retry["feedback_records"][0]["code"] == "pair_shape_invalid"
    assert _invoke(monkeypatch, after2, bad, retry=retry, rounds=3)[2] == []


def test_partial_keeps_good_shot_and_propagates_linked_feedback_by_signature(monkeypatch):
    monkeypatch.setattr(rr._msc, "_collect_repair_warnings", _collect)
    script = {"shots": [_shot(i, bad_tag="[BAD_A]" if i == 1 else "") for i in range(1, 6)]}
    audit = Issue("FACT_MISSING", "visual_risk", "两端需同时呈现动作交接", shot_id=4,
                  repair_targets=[{"shot_id": str(i), "field_path": "prompt"} for i in (4, 5)],
                  repairable=True)
    signatures_log = []
    actual = rr._target_signatures

    def trace(*args):
        out = actual(*args)
        signatures_log.append(out)
        return out

    monkeypatch.setattr(rr, "_target_signatures", trace)
    retry, effect = {}, {}
    s1, _, _, s4, s5 = script["shots"]
    reply = {"shot_replacements": [_replace(s1, prompt="画面已补足"),
                                    _replace(s4, prompt="[NEW_HARD]"),
                                    _replace(s5, prompt="对面接住")]}
    after, diag, requests = _invoke(monkeypatch, script, reply, retry=retry, effect=effect, audit=[audit])
    assert len(requests) == 1
    assert _decision(diag)["reason"] == "partial_accept"
    assert after["shots"][0]["prompt"] == "画面已补足"
    assert [{k: v for k, v in shot.items() if k != "timecode"} for shot in after["shots"][3:]] == script["shots"][3:]
    sig4, sig5 = (signatures_log[0][tid] for tid in ("shot_4", "shot_5"))
    assert sig4 == sig5
    for _, _, keys in sig4[1]:
        assert next(iter(keys))[-1] == (("shot_4", "prompt"), ("shot_5", "prompt"))
    assert [row["role"] for row in retry["feedback_records"]] == ["responsible", "related_rollback"]
    assert retry["correction_targets"] == ["shot_4", "shot_5"]
    stale_state = deepcopy(retry)
    changed_audit = Issue("FACT_MISSING", "visual_risk", "改判另一帧", shot_id=4,
                          repair_targets=[{"shot_id": "4", "field_path": "lf_desc"},
                                          {"shot_id": "5", "field_path": "prompt"}],
                          repairable=True)
    _, _, [stale_request] = _invoke(monkeypatch, after, {"shot_replacements": []},
                                    retry=stale_state, effect=effect, audit=[changed_audit])
    assert "[上一轮拒收纠偏]" not in stale_request.user_prompt

    fixed = {"shot_replacements": [_replace(s4, prompt="交出布包"), _replace(s5, prompt="接过布包")]}
    final, nextdiag, [request] = _invoke(monkeypatch, after, fixed, retry=retry, effect=effect, audit=[audit])
    schedule = next(row for row in nextdiag if row["kind"] == "repair_schedule")
    assert set(schedule["picked"]) == {"shot_4", "shot_5"}
    assert schedule["correction_targets"] == ["shot_4", "shot_5"]
    assert "det_new_hard" in request.user_inputs[-1]["content"]
    assert '"role":"related_rollback"' in request.user_inputs[-1]["content"]
    assert _decision(nextdiag)["accepted_targets"] == ["shot_4", "shot_5"]
    assert final["shots"][0] == after["shots"][0]


def test_partial_feedback_and_exhaustion_survive_finalize_revision_change(monkeypatch):
    def collector(script, _):
        out = _collect_by_tags(script)
        for rec in out["issues"]:
            if rec["code"] == "det_new_hard":
                rec.update(frame_id="lf", entity_id="旅客", field_path="frame_layouts.lf",
                           message="旅客离场后仍占据画内位置")
        return out

    monkeypatch.setattr(rr._msc, "_collect_repair_warnings", collector)
    script = {"shots": [_shot(i, bad_tag="[BAD_A]" if i == 1 else "") for i in range(1, 6)]}
    audit = Issue("FACT_MISSING", "visual_risk", "两镜同时修复交接动作", shot_id=4,
                  repair_targets=[{"shot_id": str(i), "field_path": "prompt"} for i in (4, 5)],
                  repairable=True)
    s1, _, _, s4, s5 = script["shots"]
    bad_group = [_replace(s4, prompt="[NEW_HARD]"), _replace(s5, prompt="对面接住")]
    reply = {"shot_replacements": [_replace(s1, prompt="画面已补足"), *bad_group]}
    retry, effect = {}, {}
    partial, diag, [first_req] = _invoke(monkeypatch, script, reply, retry=retry, effect=effect, audit=[audit])
    first_tx = _decision(diag)
    assert first_tx["accepted_targets"] == ["shot_1"]
    assert first_tx["rejected_targets"] == ["shot_4", "shot_5"]
    assert retry["source_revision"] == compute_script_revision(partial)

    # Simulate the commit path's _finalize(repaired) touching only the accepted
    # shot, outside the failed group's dependency neighborhood.
    finalized = deepcopy(partial)
    finalized["shots"][0]["ff_desc"] = "修后约束同步了已接纳镜头的首帧"
    finalized_rev = compute_script_revision(finalized)
    assert finalized_rev != retry["source_revision"]
    assert finalized["shots"][1:] == partial["shots"][1:]
    repeated = {"shot_replacements": bad_group}
    after, diag, [correction] = _invoke(monkeypatch, finalized, repeated,
                                        retry=retry, effect=effect, audit=[audit])
    schedule = next(row for row in diag if row["kind"] == "repair_schedule")
    assert schedule["correction_targets"] == ["shot_4", "shot_5"]
    [finding] = first_tx["per_shot"]["shot_4"]["new_blocking_records"]
    for content in (correction.user_prompt, correction.user_inputs[-1]["content"]):
        assert '"new_blocking_records"' in content
        assert all(finding[key] in content for key in ("code", "frame_id", "entity_id", "field_path", "message"))
    assert after == finalized
    assert retry["source_revision"] == finalized_rev
    assert not retry["correction_granted"] and retry["stop_reason"] == "retry_exhausted"
    assert set(retry["exhausted"]) == {"shot_4", "shot_5"}
    assert _invoke(monkeypatch, after, repeated, retry=retry, effect=effect, audit=[audit])[2] == []

    # A later global revision cannot resurrect the exhausted local group.
    after["shots"][0]["motion_desc"] += "；再次同步已接纳镜头"
    assert compute_script_revision(after) != finalized_rev
    assert _invoke(monkeypatch, after, repeated, retry=retry, effect=effect, audit=[audit])[2] == []


def test_time_only_ignores_prop_advice_and_can_share_a_round_with_ordinary_targets(monkeypatch):
    monkeypatch.setattr(rr._msc, "_collect_repair_warnings", _collect)
    script = _with_timed_cut()
    script["shots"][3]["prompt"] = "[BAD_A]"
    advisory = Issue("model_audit_PROP_MISMATCH", "advisory", "记号道具切勿采纳", shot_id=2,
                     field_path="frame_layouts.ff")
    update = {"context_bridge": "暮色渐深，入夜后远处的窗口亮起。"}
    result, diag, [req] = _invoke(
        monkeypatch, script, {"shot_replacements": [{"shot_id": "2", "updates": update},
                                                    _replace(script["shots"][3], prompt="普通镜修复")]},
        audit=[advisory],
    )
    assert _decision(diag)["accepted_targets"] == ["shot_2", "shot_4"]
    assert not _collect(result, "")["issues"]
    original = script["shots"][1]
    assert {k for k in original.keys() | result["shots"][1].keys()
            if k != "timecode" and original.get(k) != result["shots"][1].get(k)} == {"context_bridge"}
    assert result["props"] == script["props"] and script["shots"][1]["context_bridge"] == ""
    assert advisory.message == "记号道具切勿采纳"
    for prompt in (req.user_prompt, *[turn["content"] for turn in req.user_inputs]):
        assert "记号道具切勿采纳" not in prompt and "PROP_MISMATCH" not in prompt
    assert '"shot_2":"time_of_day"' in req.user_inputs[-1]["content"]
    for prompt in (req.user_prompt, req.user_inputs[0]["content"]):
        assert "已定位的原文依据" in prompt and "渐入夜色，远处亮起窗口" in prompt
    doc = json.loads(req.user_inputs[0]["content"].split("```json\n", 1)[1].split("\n```", 1)[0])
    assert doc["cut_context_read_only"]["shot_2"]["previous"]["time_of_day"] == "dusk"
    assert doc["cut_context_read_only"]["shot_2"]["next"]["time_of_day"] == "night"


@pytest.mark.parametrize("keys", [
    {"shot": {}}, {"updates": {"prompt": "入夜"}}, {"updates": {"frame_assets.ff": ["yard"]}},
    {"updates": {"context_bridge": "入夜"}, "keyframe_additions": []},
    {"updates": {"context_bridge": "入夜"}, "comment": "other"},
    {"updates": [{"field_path": "context_bridge", "value": "入夜"}]},
    {"updates": {"time_of_day": "twilight"}}, {"updates": {"duration_sec": 3}},
])
def test_time_narrow_rejects_mixed_and_unauthorized_answers(monkeypatch, keys):
    monkeypatch.setattr(rr._msc, "_collect_repair_warnings", _collect)
    script = _with_timed_cut()
    result, diag, _ = _invoke(monkeypatch, script, {"shot_replacements": [{"shot_id": "2", **keys}]})
    assert result == script
    assert any(row.get("reason") == "rejected_by_validation" for row in diag)


def test_time_narrow_rolls_back_a_jump_shifted_to_an_unedited_neighbor(monkeypatch):
    monkeypatch.setattr(rr._msc, "_collect_repair_warnings", _collect)
    script = _with_timed_cut()
    retry = {}
    bad = {"shot_replacements": [{"shot_id": "2", "updates": {"time_of_day": "dusk"}}]}
    after, diag, _ = _invoke(monkeypatch, script, bad, retry=retry)
    assert after == script
    shot2 = _decision(diag)["per_shot"]["shot_2"]
    assert shot2["reason"] == "cross_shot_new_blocking"
    [finding] = shot2["new_blocking_records"]
    assert finding["code"] == "time_of_day_jump" and finding["shot_id"] == 3
    assert retry["correction_targets"] == ["shot_2"]  # not the bystander
    fixed = {"shot_replacements": [{"shot_id": "2", "updates": {"context_bridge": "暮色渐深，入夜后启灯。"}}]}
    final, diag, [request] = _invoke(monkeypatch, after, fixed, retry=retry)
    assert '"shot_id":3' in request.user_inputs[-1]["content"]
    assert _decision(diag)["accepted_targets"] == ["shot_2"]
    assert not _collect(final, "")["issues"]


@pytest.mark.parametrize("competing", ["deterministic", "audit", "linked"])
def test_time_mode_not_used_when_another_hard_or_linked_task_exists(monkeypatch, competing):
    monkeypatch.setattr(rr._msc, "_collect_repair_warnings", _collect)
    script = _with_timed_cut()
    issues = []
    if competing == "deterministic":
        script["shots"][1]["prompt"] = "[BAD_A]"
    elif competing == "audit":
        issues = [Issue("PROP_CONTINUITY", "visual_risk", "同镜真实硬阻断", shot_id=2)]
    else:
        issues = [Issue("FACT_MISSING", "visual_risk", "联动修复", shot_id=3, repairable=True,
                        repair_targets=[{"shot_id": str(i), "field_path": "ff_desc"} for i in (2, 3)])]
    _, _, [request] = _invoke(monkeypatch, script, {"shot_replacements": []}, audit=issues)
    assert '"shot_2":"time_of_day"' not in request.user_inputs[-1]["content"]
