"""WP8 prop registration is a narrowly scoped append, never a separate root edit."""
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from _text_gen.deepseek_schema import REPAIR_SHOT_PROP_ADDITION_SCHEMA, REPAIR_SHOT_PROP_SPLIT_SCHEMA, REPAIR_SHOT_REPLACEMENT_SCHEMA
from step01_script_gen import audit
from step01_script_gen.constraints import world_state as ws
from step01_script_gen.orchestrator import repair_accept, repair_props, repair_round
from tests.step01_script_gen._repair_test_helpers import complete_shot


_OLD = {"id": "old", "name": "木盒"}
_NEW = {"id": "new", "name": "布包"}
_TEXT = "甲遗落木盒，后来乙提着布包走近。他说：“请留步。”"


def _draft():
    def shot(index, name, rows, label=()):
        s = complete_shot(index)
        actor = {"name": name, "presence": "present", "on_screen": True,
                 "position": "画中", "pose": "站立", "props": list(label),
                 "support": {"id": "yard"}}
        s.update(timecode={"start": 6.0 * (index - 1), "end": 6.0 * index},
                 char_layout=[{"name": name, "position": "画中"}],
                 keyframes=[], frame_layouts={"ff": [actor], "lf": [deepcopy(actor)], "kfs": []},
                 frame_prop_states={"ff": rows, "lf": [], "kfs": []},
                 frame_coverage={"ff": {"coverage": "unknown"}, "lf": {"coverage": "unknown"}, "kfs": []},
                 frame_assets={"ff": ["yard"], "lf": ["yard"], "kfs": []})
        return s
    return {
        "spatial_contract": {"version": 1, "spaces": [{"id": "yard", "kind": "area", "name": "院"}]},
        "props": [dict(_OLD)],
        "shots": [shot(1, "甲", [{"id": "old", "state": "lost"}]),
                  shot(2, "乙", [{"id": "old", "state": "held", "holder": "乙"}], ("木盒",)),
                  shot(3, "丙", [])],
    }


def _candidate(script):
    out = deepcopy(script)
    s = out["shots"][1]
    s["frame_prop_states"]["ff"][0]["id"] = "new"
    s["frame_layouts"]["ff"][0]["props"] = ["布包"]
    return out


def _native(script):
    return ws.spatial_admission_findings(script) + ws.replay_world_state(script)["findings"]


def _stage(before, after, additions, targets=("shot_2",), records=None, novel=_TEXT):
    scope = repair_props.addition_witnesses(
        before, _native(before) if records is None else records, targets)
    return repair_props.stage_prop_additions(
        before, after, additions, scope, set(targets), dict.fromkeys(targets, novel))


def _issue(code, shot_id=3):
    return {"code": code, "severity": "hard", "shot_id": shot_id}


def _split(frames=("ff",), new=None):
    return {"shot_id": "2", "prop_split": {"old_id": "old", "frames": list(frames),
                                          "new_prop": deepcopy(_NEW if new is None else new)}}


def _round(monkeypatch, draft, payload, *, local_contract=None, extra_issues=None, audit_issues=()):
    request = []
    def mocked_collect(doc, _):
        return {"issues": [*_native(doc), *(extra_issues(doc) if extra_issues else [])]}
    def generate(req):
        request.append(req)
        return SimpleNamespace(success=True, text=json.dumps(payload, ensure_ascii=False), usage=None)
    monkeypatch.setattr(repair_round._msc, "_collect_repair_warnings", mocked_collect)
    monkeypatch.setattr(repair_round._mrt, "create_service", lambda *_: SimpleNamespace(generate=generate))
    diag = []
    result = repair_round._repair_shot_warnings(
        draft, _TEXT, max_rounds=1, repair_diag=diag, local_contract=local_contract, audit_issues=audit_issues)
    return result, diag, request


def test_native_round_can_append_and_resolve_without_rewriting_lost_prop(monkeypatch):
    draft = _draft()
    before = deepcopy(draft)
    payload = {"shot_replacements": [_split()]}
    result, diag, requests = _round(monkeypatch, draft, payload)
    assert draft == before
    assert result["props"] == [_OLD, _NEW]
    assert result["shots"][0]["frame_prop_states"] == draft["shots"][0]["frame_prop_states"]
    assert not any(r["severity"] == "hard" for r in _native(result))
    decision = next(row for row in diag if row["kind"] == "per_shot_commit")
    assert decision["accepted_targets"] == ["shot_2"] and decision["resolved"] == 1
    assert len(requests) == 1 and requests[0].json_schema is REPAIR_SHOT_PROP_SPLIT_SCHEMA
    assert result["shots"][1] == _candidate(before)["shots"][1]
    for form in (requests[0].user_prompt, requests[0].user_inputs[-1]["content"]):
        assert "prop_split" in form and "布包" in form
        assert "new_prop.name 和别名必须逐字取自 source_excerpts 中该目标镜" in form
        assert "不要沿用旧实例的名称或别名，不要从其他镜取名" in form
        assert "该镜原文无法区分新旧实例时不提交" in form
    assert audit._audit_spatial_registry(result)["props"] == [_OLD, _NEW]


@pytest.mark.parametrize("additions", [
    None, {}, [{"id": "old", "name": "布包"}],
    [dict(_NEW), dict(_NEW)], [{"id": "new", "name": "木盒"}],
    [{"id": "new", "name": "布包", "aliases": ["木盒"]}],
    [{"id": "new", "name": "伪登记"}],
    [{"id": "new", "name": "布包", "aliases": "布袋"}],
    [{"id": "new", "name": "布包", "tag": "rewrite"}],
    [{"id": " new", "name": "布包"}], [{"id": "bad/id", "name": "布包"}],
    [{"id": "other", "name": "布包"}],
])
def test_invalid_registration_fails_without_mutating_candidate(additions):
    draft = _draft()
    after = _candidate(draft)
    unchanged = deepcopy(after)
    with pytest.raises(ValueError):
        _stage(draft, after, additions)
    assert after == unchanged


@pytest.mark.parametrize("mutation", ["other_shot", "hook", "history", "root", "fake_event", "wrong_holder", "no_label", "offscreen",
                                    "unwitnessed_frame", "ghost_old"])
def test_forged_scope_history_or_visibility_cannot_authorize_an_append(mutation):
    draft = _draft()
    after = _candidate(draft)
    state = after["shots"][1]["frame_prop_states"]["ff"][0]
    match mutation:
        case "other_shot":
            after["shots"][2]["frame_prop_states"]["ff"] = [deepcopy(state)]
        case "hook":
            after["hook"] = deepcopy(after["shots"][1])
        case "history":
            after["shots"][0]["frame_prop_states"]["ff"][0]["state"] = "held"
        case "root":
            after["props"][0]["name"] = "偷换"
        case "fake_event":
            state["event"] = "重新拾回"
        case "wrong_holder":
            state["holder"] = "甲"
        case "offscreen":
            after["shots"][1]["frame_layouts"]["ff"][0]["on_screen"] = None
        case "no_label":
            after["shots"][1]["frame_layouts"]["ff"][0]["props"] = []
        case "unwitnessed_frame":
            after["shots"][1]["frame_prop_states"]["lf"] = [deepcopy(state)]
        case "ghost_old":
            after["shots"][1]["frame_prop_states"]["ff"].append({"id": "old", "state": "held", "holder": "乙"})
    with pytest.raises(ValueError):
        _stage(draft, after, [_NEW], ("shot_1", "shot_2", "shot_3"))


def test_unauthorized_round_and_missing_root_remain_fail_closed(monkeypatch):
    draft = _draft()
    after = _candidate(draft)
    payload = {"shot_replacements": [{"shot_id": "2", "shot": after["shots"][1]}]}
    result, diag, _ = _round(monkeypatch, draft, payload)
    assert result == draft
    assert any("prop-only repair requires" in row.get("detail", "") for row in diag)

    payload = {"shot_replacements": [_split()], "props": []}
    result, diag, _ = _round(monkeypatch, draft, payload)
    assert result == draft and any(row.get("reason") == "invalid_prop_additions" for row in diag)
    assert "prop_additions" not in REPAIR_SHOT_REPLACEMENT_SCHEMA["schema"]["properties"]
    assert repair_props.addition_witnesses(draft, _native(draft), {"shot_3"}) == set()
    assert repair_props.addition_witnesses({"spatial_contract": {}}, _native(draft), {"shot_2"}) == set()
    with pytest.raises(ValueError, match="native blocking"):
        _stage(draft, after, [_NEW], records=[_issue("model_audit_PROP_CONTINUITY", 2)])


@pytest.mark.parametrize("failure", ["shot", "global"])
def test_mixed_batch_rolls_back_prop_with_owner_even_during_global_trial(monkeypatch, failure):
    draft = _draft()
    after = _candidate(draft)
    after["shots"][2]["ff_desc"] = "丙看向院门"
    payload = {"shot_replacements": [_split(), {"shot_id": "3", "shot": after["shots"][2]}]}
    seen = []
    def issues(doc):
        active = doc["shots"][1]["frame_prop_states"]["ff"][0]["id"] == _NEW["id"]
        root = _NEW in doc["props"]
        assert active == root  # true even inside collector calls for rollback trials
        seen.append((active, doc["shots"][2]["ff_desc"]))
        records = []
        if doc["shots"][2]["ff_desc"] != after["shots"][2]["ff_desc"]:
            records.append(_issue("synthetic_old_staging"))
        if active:
            records.append(_issue("synthetic_failure", 2 if failure == "shot" else None))
        return records
    result, diag, _ = _round(monkeypatch, draft, payload, extra_issues=issues)
    assert result["props"] == [_OLD]
    assert result["shots"][1]["frame_prop_states"] == draft["shots"][1]["frame_prop_states"]
    assert result["shots"][2]["ff_desc"] == after["shots"][2]["ff_desc"]
    decision = next(x for x in diag if x["kind"] == "per_shot_commit")
    assert decision["accepted_targets"] == ["shot_3"] and decision["rejected_targets"] == ["shot_2"]
    assert any(on for on, _ in seen)


def test_atomic_groups_also_remove_the_registry_row(monkeypatch):
    draft = _draft()
    after = _candidate(draft)
    after["shots"][2]["ff_desc"] = "丙望向门口"
    owners = _stage(draft, after, [_NEW])
    def collect(doc):
        issues = list(_native(doc))
        if doc["shots"][2]["ff_desc"] == after["shots"][2]["ff_desc"]:
            issues.append(_issue("failed_neighbor"))
        return {"issues": issues}
    verdict = repair_accept.evaluate_per_shot_commit(
        draft, after, ["shot_2", "shot_3"], repair_groups=[{"shot_2", "shot_3"}],
        collect_fn=collect, prop_addition_owners=owners)
    assert verdict["script"] == draft and verdict["rejected_targets"] == ["shot_2", "shot_3"]

def test_no_local_excerpt_keeps_legacy_schema_and_disallows_append(monkeypatch):
    draft = _draft()
    s = draft["shots"][1]
    s["narration_segment"] = "乙：没有出现在源文的对白。"
    s["subtitle"] = s["narration_segment"]
    payload = {"shot_replacements": [{"shot_id": "2", "shot": _candidate(draft)["shots"][1]}],
               "prop_additions": [_NEW]}
    result, diag, requests = _round(monkeypatch, draft, payload)
    assert result == draft and any(row.get("reason") == "invalid_prop_additions" for row in diag)
    assert len(requests) == 1 and requests[0].json_schema is REPAIR_SHOT_REPLACEMENT_SCHEMA
    assert "prop_additions" not in requests[0].user_prompt


@pytest.mark.parametrize("intent", [
    _split(("ff", "lf")), _split(("ff", "ff")), _split((), _NEW),
    _split(new={**_NEW, "name": "源文没有的布包"}), _split(new={**_NEW, "id": "old"}),
    _split(new={**_NEW, "aliases": ["木盒"]}),
])
def test_invalid_split_does_not_leave_a_root_append(monkeypatch, intent):
    draft = _draft()
    result, _, _ = _round(monkeypatch, draft, {"shot_replacements": [intent]})
    assert result == draft


def test_mixed_subject_patch_locks_ledgers_and_does_not_rewrite_other_targets(monkeypatch):
    draft = _draft()
    assert not any(r.get("shot_id") == 3 and r["severity"] == "hard" for r in _native(draft))
    audit_issue = {"code": "model_audit_SUBJECT_MISSING", "severity": "visual_risk", "shot_id": 3,
                   "message": "构图缺少羊和骑在羊背上的孩子"}
    original = draft["shots"][2]
    entries = deepcopy(original["frame_layouts"]["ff"]) + [
        {"name": "羊", "on_screen": True, "presence": "unknown", "position": "画左"},
        {"name": "孩子", "on_screen": True, "presence": "unknown", "position": "画左羊背上",
         "support": {"surface": "羊背"}},
    ]
    patch = {"shot_id": "3", "updates": {"ff_desc": "画左，孩子坐在羊背上。", "frame_layouts.ff": entries}}

    result, diag, req = _round(monkeypatch, draft, {"shot_replacements": [_split(), patch]},
                               audit_issues=[audit_issue])
    committed = next(x for x in diag if x["kind"] == "per_shot_commit")
    assert committed["accepted_targets"] == ["shot_2", "shot_3"]
    assert result["shots"][2]["frame_layouts"]["ff"] == entries
    assert result["shots"][2]["frame_layouts"]["lf"] == original["frame_layouts"]["lf"]
    assert result["props"] == [_OLD, _NEW] and len(req) == 1
    for field in ("frame_coverage", "frame_assets", "frame_prop_states", "keyframes", "duration_sec", "speech"):
        assert result["shots"][2].get(field) == original.get(field)

    for bad in (
        {**patch, "updates": {**patch["updates"], "frame_coverage.ff": {}}},
        {**patch, "updates": {"keyframes.0.desc": "凭空插入"}},
        {"shot_id": "3", "shot": {**original, "ff_desc": "画左"}},
    ):
        result, diag, _ = _round(monkeypatch, draft, {"shot_replacements": [_split(), bad]},
                                 audit_issues=[audit_issue])
        decision = next(x for x in diag if x["kind"] == "per_shot_commit")
        assert decision["accepted_targets"] == ["shot_2"]
        assert result["shots"][2] == original

    result, diag, _ = _round(
        monkeypatch, draft, {"shot_replacements": [_split(new={**_NEW, "name": "源文没有的布包"}), patch]},
        audit_issues=[audit_issue],
    )
    assert next(x for x in diag if x["kind"] == "per_shot_commit")["accepted_targets"] == ["shot_3"]
    assert result["props"] == [_OLD] and result["shots"][1] == draft["shots"][1]


def test_other_native_issues_keep_legacy_full_shot_path(monkeypatch):
    draft = _draft()
    payload = {"shot_replacements": [{"shot_id": "2", "shot": _candidate(draft)["shots"][1]}],
               "prop_additions": [_NEW]}
    result, _, requests = _round(monkeypatch, draft, payload, extra_issues=lambda _: [_issue("other", 2)])
    assert len(requests) == 1 and requests[0].json_schema is REPAIR_SHOT_PROP_ADDITION_SCHEMA
    assert result["props"] == [_OLD, _NEW]

@pytest.mark.parametrize("ids", [("shot_2", "shot_3"), ("shot_3", "shot_2")])
def test_narrow_guidance_preserves_target_order(ids):
    picked = dict.fromkeys(ids)
    audit_issues = {
        "shot_3": [(0, {"code": "model_audit_SUBJECT_MISSING", "severity": "visual_risk"})],
    }
    det = {"shot_2": [("world_lost_prop_reappeared", 2, "ff", "old", "")]}
    witnesses = {("shot_2", "ff", "old")}
    modes = repair_round._narrow_modes(_draft(), picked, [], det, {}, audit_issues, witnesses)
    guidance = repair_round._mrp.build_narrow_guidance(modes, witnesses)
    wire = json.loads(guidance.splitlines()[-1])
    assert tuple(wire["write_mode"]) == ids
    assert wire["write_mode"] == {"shot_2": "prop", "shot_3": "subject"}
