"""Offline positive proof, counterexamples and issue-specific audit witness."""
from copy import deepcopy
import hashlib
import json

import pytest

from shared.plan_cache import plan_digest
from shared.quality_gate import compute_script_revision
from step01_script_gen.director_attire_closure import bind_baseline, derive_condition, prove_replacement, verify_closure
from step01_script_gen.quality_issues import DIRECTOR_RULE_SOURCE_FINGERPRINT, Issue


ACTOR = "巡查员甲"
OLD = "旧衣旧帽的巡查员甲"
NEW = "已换上金纹长衫、头戴黑纱的巡查员甲"


def _case():
    row = {"name": ACTOR, "presence": "present", "on_screen": True,
           "support": {"id": "room", "region_id": "table"}}
    props = [{"id": "a", "appearance": "金纹长衫", "state": "worn", "worn_by": ACTOR},
             {"id": "b", "appearance": "黑纱帽", "state": "worn", "worn_by": ACTOR},
             {"id": "c", "appearance": "木身份牌", "state": "worn", "worn_by": ACTOR},
             {"id": "d", "appearance": "旧布衫", "state": "placed", "former_worn_by": ACTOR}]
    for r in props:
        r.update(space_id="room", region_id="table")
    shot = {"index": 1, "prompt": "室内，" + OLD + "静坐。",
            "frame_layouts": {"ff": [row], "lf": [deepcopy(row)]},
            "frame_prop_states": {"ff": props, "lf": deepcopy(props)},
            "director_state_delta": {"status": "unchanged", "changes": []}}
    issue = Issue("model_audit_PROP_CONTINUITY", "visual_risk",
                  ACTOR + "已经亮明身份，本镜账本为长衫、黑纱、身份牌在身、旧布衫已置下；画面仍写旧形象。"
                  "；建议：将 prompt 中“" + OLD + "”改为“" + NEW + "”，账本保持 worn 状态不变。",
                  "1", "ff", ACTOR, field_path="prompt", evidence=OLD,
                  repair_targets=[{"shot_id": "1", "field_path": "prompt"}], repairable=True)
    baseline = {"shots": [shot, {"index": 2, "prompt": "另一镜"}], "characters": [ACTOR], "plan_id": "plan"}
    after = deepcopy(baseline)
    after["shots"][0]["prompt"] = shot["prompt"].replace(OLD, NEW)
    return issue, baseline, after


class FakeRepair:
    def __init__(self):
        self.sources = {}

    def register(self, script):
        raw = {"plan_sha256": "plan", "initial": "bound", "shots": [
            {"visual": {"prompt": shot["prompt"]}} for shot in script["shots"]]}
        digest = plan_digest(raw)
        self.sources[digest] = raw
        script["step01_v2_source_sha256"] = digest
        script["script_revision"] = compute_script_revision(script)

    def source_for(self, script):
        return deepcopy(self.sources[script["step01_v2_source_sha256"]])


def _audit(script, issues=(), scope=None):
    a = {"input_revision": compute_script_revision(script), "audit_scope": "final_after_deterministic_fixes",
         "status": "ok", "audit_status": "ok", "error": "", "issues": list(issues),
         "run_id": "test-run", "created_at": "2027-01-01T12:00:00", "usage": {"input_tokens": 42, "output_tokens": 12},
         "rule_source_fingerprint": DIRECTOR_RULE_SOURCE_FINGERPRINT}
    if scope is not None:
        a["audit_delta"] = {"verify_only": True, "scope": scope}
    return a


@pytest.mark.parametrize("case", ["unchanged", "remove", "generic", "wrong_actor", "wrong_clothes", "negated",
                                  "extra_edit", "changed_ledger", "changed_placed", "duplicate_evidence"])
def test_attire_negative(case):
    issue, before, after = _case()
    condition = derive_condition(before["shots"][0], issue)
    assert condition and prove_replacement(before, after, issue, condition)
    if case == "unchanged":
        after = before
    elif case == "remove":
        after["shots"][0]["prompt"] = before["shots"][0]["prompt"].replace(OLD, "")
    elif case == "generic":
        after["shots"][0]["prompt"] = before["shots"][0]["prompt"].replace(OLD, ACTOR)
    elif case == "wrong_actor":
        after["shots"][0]["prompt"] = after["shots"][0]["prompt"].replace(ACTOR, "其他人")
    elif case == "wrong_clothes":
        after["shots"][0]["prompt"] = after["shots"][0]["prompt"].replace("金纹长衫", "破布衣")
    elif case == "negated":
        after["shots"][0]["prompt"] = after["shots"][0]["prompt"].replace("已换上", "尚未换上")
    elif case == "extra_edit":
        after["shots"][0]["prompt"] += "门外燃火"
    elif case == "changed_ledger":
        after["shots"][0]["frame_prop_states"]["lf"][2]["worn_by"] = "别的人"
    elif case == "changed_placed":
        after["shots"][0]["frame_prop_states"]["ff"][3]["state"] = "worn"
    else:
        before["shots"][0]["prompt"] += OLD
    assert not prove_replacement(before, after, issue, condition)


@pytest.mark.parametrize("case", ["invalid_condition", "multiple_suggestions", "ambiguous_prop", "midframe", "bad_positive"])
def test_condition_declines_unbound_evidence(case):
    issue, before, _ = _case()
    shot = before["shots"][0]
    if case == "invalid_condition":
        issue.closure_condition = "invalid_director_closure"
    elif case == "multiple_suggestions":
        issue.message += "另可更换服饰"
    elif case == "ambiguous_prop":
        shot["frame_prop_states"]["ff"].append(dict(shot["frame_prop_states"]["ff"][0], id="e"))
    elif case == "midframe":
        shot["keyframes"] = [{"t_sec": 1}]
        shot["frame_layouts"]["kfs"] = [deepcopy(shot["frame_layouts"]["ff"])]
        shot["frame_prop_states"]["kfs"] = [deepcopy(shot["frame_prop_states"]["ff"])]
        shot["frame_prop_states"]["kfs"][0][0]["state"] = "placed"
    else:
        issue.message = issue.message.replace("已换上", "尚未换上")
    assert derive_condition(shot, issue) is None


def _raw_ledger(tmp_path, issue, audit, *, invalid=False):
    directory = tmp_path / "step01_call_bodies"
    directory.mkdir()
    cid = "abc123"
    body, prompt = directory / (cid + ".txt"), directory / (cid + ".prompt.txt")
    raw = issue.to_dict()
    if invalid:
        raw["closure_condition"] = {"wrong": "invalid"}
    data = json.dumps({"issues": [raw]}, ensure_ascii=False).encode("utf8")
    sent = b"fixture-only audit input"
    body.write_bytes(data)
    prompt.write_bytes(sent)
    record = {"run_id": audit["run_id"], "ts": audit["created_at"], "phase": "final_audit",
              "schema": "script_audit", "call_id": cid, "ok": True, "archived": True, "truncated": False,
              "input_tokens": 42, "output_tokens": 12, "response_path": str(body), "prompt_path": str(prompt),
              "response_bytes": len(data), "response_sha1": hashlib.sha1(data).hexdigest(),
              "prompt_bytes": len(sent), "prompt_sha256": hashlib.sha256(sent).hexdigest()}
    ledger = tmp_path / "step01_calls.jsonl"
    ledger.write_text(json.dumps(record) + "\n", encoding="utf8")
    return ledger


def _witness_case(tmp_path):
    issue, before, after = _case()
    repair = FakeRepair()
    repair.register(before)
    repair.register(after)
    record = {"issue": issue, "baseline_script": deepcopy(before), "source_revision": compute_script_revision(before)}
    audit = _audit(before, [issue.to_dict()])
    ledger = _raw_ledger(tmp_path, issue, audit)
    bind_baseline(record, before, audit, repair, {"1", "2"}, ledger=ledger)
    assert record.get("attire_baseline")
    return issue, record, after, repair


def test_issue_specific_witness_rechecked_across_delta(tmp_path):
    issue, record, after, repair = _witness_case(tmp_path)
    assert verify_closure(record, after, _audit(after, scope=[2]), repair, {"2"}) is None
    proof = verify_closure(record, after, _audit(after, scope=[1, 2]), repair, {"1"})
    assert proof and not proof["witness_carried"]
    later = deepcopy(after)
    later["shots"][1]["prompt"] = "另一镜更新"
    repair.register(later)
    delta = _audit(later, scope=[2])
    proof2 = verify_closure(record, later, delta, repair, {"2"})
    assert proof2 and proof2["witness_carried"] and proof2["audit_witness"]["audited_revision"] == proof["revalidated_revision"]
    assert proof2["revalidated_revision"] != proof["revalidated_revision"]
    record.pop("attire_witness")
    assert verify_closure(record, later, delta, repair, {"2"}) is None


@pytest.mark.parametrize("case", ["tamper", "other_context", "repeated_issue", "wrong_revision", "fake_scope", "truncated"])
def test_witness_invalidates(case, tmp_path):
    issue, record, after, repair = _witness_case(tmp_path)
    assert verify_closure(record, after, _audit(after, scope=[1]), repair, {"1"})
    later = deepcopy(after)
    later["shots"][1]["prompt"] = "另一镜更新"
    if case == "other_context":
        later["characters"] = ["他人"]
    repair.register(later)
    audit = _audit(later, scope=[2])
    if case == "tamper":
        record["attire_witness"]["audit_sha256"] = "fake"
    elif case == "repeated_issue":
        audit["issues"] = [issue.to_dict()]
    elif case == "wrong_revision":
        audit["input_revision"] = "wrong"
    elif case == "truncated":
        audit["truncated"] = True
    elif case == "fake_scope":
        record.pop("attire_witness")
        assert verify_closure(record, later, audit, repair, {"1"}) is None
        return
    assert verify_closure(record, later, audit, repair, {"2"}) is None


def test_baseline_requires_exact_original_audit_row(tmp_path):
    issue, before, _ = _case()
    repair = FakeRepair()
    repair.register(before)
    record = {"issue": issue, "baseline_script": before, "source_revision": compute_script_revision(before)}
    rec = dict(issue.to_dict(), closure_condition="invalid_director_closure")
    audit = _audit(before, [rec])
    ledger = _raw_ledger(tmp_path, issue, audit)
    bind_baseline(record, before, audit, repair, {"1"}, ledger=ledger)
    assert "attire_baseline" not in record

def test_raw_invalid_condition_never_becomes_legacy_authority(tmp_path):
    issue, before, _ = _case()
    repair = FakeRepair()
    repair.register(before)
    record = {"issue": issue, "baseline_script": before, "source_revision": compute_script_revision(before)}
    audit = _audit(before, [issue.to_dict()])
    ledger = _raw_ledger(tmp_path, issue, audit, invalid=True)
    bind_baseline(record, before, audit, repair, {"1"}, ledger=ledger)
    assert "attire_baseline" not in record
