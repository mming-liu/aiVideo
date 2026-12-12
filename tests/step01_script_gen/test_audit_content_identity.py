"""S05：内容身份与恢复判定（2026-11-11）.

要证明的：
  1. `run_id` 是运行诊断，不进请求字节——同一份冻结输入重跑得到同一个内容身份；
  2. 原文 / 计划 / 送审稿 / 契约任一变化 ⇒ 身份变化（失配必须明确）；
  3. 给了期望身份时，旧审计缺身份或身份不符一律拒收，**不退回** revision 弱判据。
"""
from __future__ import annotations

import json

import pytest


@pytest.fixture
def chapter(tmp_path, monkeypatch):
    import step01_script_gen.main as m

    monkeypatch.setattr(m, "CHAPTER_DIR", tmp_path)
    monkeypatch.setattr(m, "OUTPUT_FILE", tmp_path / "script_result.json")
    monkeypatch.setattr(m, "SCRIPT_FILE", tmp_path / "script_result.json")
    return tmp_path


def _shot(i: int) -> dict:
    return {"index": i, "duration_sec": 5.0, "main_subject": "甲",
            "ff_desc": "甲站立", "lf_desc": "甲转身", "motion_desc": "甲转身",
            "prompt": "[中景] 甲转身", "narration_segment": "",
            "scene": "院内", "location": "院中", "clip_transition": "硬切",
            "context_bridge": "", "frame_layouts": {}, "keyframes": []}


def _script(n: int = 2) -> dict:
    return {"title": "t", "shots": [_shot(i) for i in range(1, n + 1)],
            "characters": [], "hook": None}


def _payload(script: dict, *, content_identity="", source_identity="") -> dict:
    import step01_script_gen.main as m
    from shared.config import duration_band as _db
    from shared.quality_gate import compute_script_revision
    from shared.shot_ledger import current_semantic_standard
    from step01_script_gen.audit import audit_prompt_version

    payload = {
        "status": "ok", "model": "fake-model", "error": "", "issues": [],
        "input_revision": compute_script_revision(script),
        "rule_source_fingerprint": m.RULE_SOURCE_FINGERPRINT,
        "audit_scope": m.STEP01_AUDIT_SCOPE,
        "semantic_standard": current_semantic_standard(script),
        "duration_band": _db(),
        "audit_prompt_version": audit_prompt_version(),
        "audit_focus_version": m._audit_focus_version(),
        "created_at": "2026-11-11T00:00:00",
        "run_id": "test-run",
    }
    if content_identity:
        payload["content_identity"] = content_identity
    if source_identity:
        payload["source_identity"] = source_identity
    return payload


def test_run_id_is_diagnostic_and_not_in_request_bytes():
    from step01_script_gen import audit

    script = _script()
    meta_a = {"input_revision": "r", "run_id": "run-A"}
    meta_b = {"input_revision": "r", "run_id": "run-B"}
    prompt_a = audit.build_audit_prompt("原文", {}, script, metadata=meta_a)
    prompt_b = audit.build_audit_prompt("原文", {}, script, metadata=meta_b)
    assert prompt_a == prompt_b
    assert "run-A" not in prompt_a and "run-B" not in prompt_b
    # payload 仍保留 run_id（诊断字段不因身份剔除而丢失）
    assert audit.content_metadata(meta_a) == {"input_revision": "r"}


def test_content_identity_is_stable_across_runs():
    import step01_script_gen.main as m

    script = _script()
    a = m._final_audit_identity(script, "原文", {}, ["f"], "m", "run-A")
    b = m._final_audit_identity(script, "原文", {}, ["f"], "m", "run-B")
    assert a == b


def test_content_identity_changes_with_novel_plan_and_script():
    import step01_script_gen.main as m

    script = _script()
    base = m._final_audit_identity(script, "原文", {"b": 2}, ["f"], "m", "run")
    assert m._final_audit_identity(script, "改过的原文", {"b": 2}, ["f"], "m", "run") != base
    assert m._final_audit_identity(script, "原文", {"b": 3}, ["f"], "m", "run") != base
    assert m._final_audit_identity(script, "原文", {"b": 2}, ["f2"], "m", "run") != base
    changed = _script()
    changed["shots"][0]["ff_desc"] = "改过之后"
    assert m._final_audit_identity(changed, "原文", {"b": 2}, ["f"], "m", "run") != base


def test_source_identity_changes_with_source_and_plan(chapter):
    import step01_script_gen.main as m

    script = _script()
    base = m._final_audit_source_identity(script, "原文", {"b": 2}, "m")
    assert m._final_audit_source_identity(script, "改过的原文", {"b": 2}, "m") != base
    assert m._final_audit_source_identity(script, "原文", {"b": 3}, "m") != base
    assert m._final_audit_source_identity(_script(3), "原文", {"b": 2}, "m") != base


def test_reuse_requires_matching_content_identity(chapter):
    import step01_script_gen.main as m
    from shared.json_io import atomic_dump_json

    script = _script()
    identity = m._final_audit_identity(script, "原文", {}, ["f"], "m", "run")
    atomic_dump_json(chapter / "step01_audit.json",
                     _payload(script, content_identity=identity),
                     ensure_ascii=False, indent=2)

    assert m._reusable_final_audit(script, expected_identity=identity) is not None
    assert m._reusable_final_audit(script, expected_identity="other") is None


def test_legacy_audit_without_identity_is_rejected_not_trusted(chapter):
    import step01_script_gen.main as m
    from shared.json_io import atomic_dump_json

    script = _script()
    atomic_dump_json(chapter / "step01_audit.json", _payload(script),
                     ensure_ascii=False, indent=2)
    # 旧审计没有身份字段 ⇒ 复用证据不足，必须拒收
    assert m._reusable_final_audit(script, expected_identity="whatever") is None
    # 来源身份同理
    assert m._reusable_final_audit(script, expected_source_identity="whatever") is None
    # 未给期望身份的历史调用保留原语义（生产入口必须给）
    assert m._reusable_final_audit(script) is not None


def test_source_identity_reuse_path(chapter):
    import step01_script_gen.main as m
    from shared.json_io import atomic_dump_json

    script = _script()
    src = m._final_audit_source_identity(script, "原文", {}, "m")
    atomic_dump_json(chapter / "step01_audit.json",
                     _payload(script, source_identity=src),
                     ensure_ascii=False, indent=2)
    assert m._reusable_final_audit(script, expected_source_identity=src) is not None
    assert m._reusable_final_audit(script, expected_source_identity="other") is None

def test_scoped_rules_actual_wire_reuse_and_fresh_deterministic_gate(chapter, monkeypatch):
    from pathlib import Path
    from types import SimpleNamespace

    from _text_gen.models import TextGenerationResult
    from shared.quality_gate import QualityGateError, attach_gate_metadata, require_semantic_gate
    from shared.shot_ledger import build_ledger, current_semantic_identity, plan_incremental
    from step01_script_gen import audit, commit_gate, quality_issues
    from step01_script_gen.orchestrator import final_audit as fa

    requests = []

    def offline(request):
        requests.append((request.system_prompt, request.user_prompt, request.json_schema))
        return TextGenerationResult(success=True, text=json.dumps({"issues": []}))

    monkeypatch.setattr(audit, "create_service", lambda *_: SimpleNamespace(generate=offline))
    monkeypatch.setattr(commit_gate, "pre_audit_enabled", lambda: False)
    monkeypatch.setenv("STEP01_AUDIT_ADJUDICATION", "0")
    monkeypatch.delenv("STEP01_AUDIT_SOURCE", raising=False)
    default = _script()
    director = _script()
    director["step01_v2_source_sha256"] = "x"
    director["shots"][0]["director_state_delta"] = {"status": "unchanged", "changes": []}
    plan = {"required_facts": ["甲转身"]}
    novel, focus, model = "原文", ["f"], "m"

    def produce(s):
        return fa._run_final_semantic_audit(s, novel, plan, model=model, focus=focus, run_id="x")

    def reusable(s):
        return fa._reusable_final_audit(
            s, expected_identity=fa._final_audit_identity(s, novel, plan, focus, model, "other"),
            expected_source_identity=fa._final_audit_source_identity(s, novel, plan, model),
        )

    legacy_result, director_result = produce(default), produce(director)
    assert legacy_result["status"] == director_result["status"] == "ok"
    old = [current_semantic_identity(s) for s in (default, director)]
    ledgers = [build_ledger(s, [], rule_fingerprint="old", semantic_identity=identity)
               for s, identity in zip((default, director), old)]

    # A changed private source alters the actual Director deterministic and
    # semantic consumers; the default chapter can't consume this source.
    canonical_digest = quality_issues._module_ast_digest
    def simulate_private_source(path, **kwargs):
        return (b"new Director evidence" if Path(path).name == "handoff_evidence.py"
                else canonical_digest(path, **kwargs))
    monkeypatch.setattr(quality_issues, "_module_ast_digest", simulate_private_source)
    assert quality_issues._compute_rule_source_fingerprint() == quality_issues.RULE_SOURCE_FINGERPRINT
    assert quality_issues._compute_rule_source_fingerprint(director=True) != quality_issues.DIRECTOR_RULE_SOURCE_FINGERPRINT
    monkeypatch.setattr(audit, "_DIRECTOR_STATE_RULE", "new Director audit criterion")
    assert not plan_incremental(ledgers[0], default, semantic_identity=current_semantic_identity(default))["to_audit"]
    assert plan_incremental(ledgers[1], director, semantic_identity=current_semantic_identity(director))["to_audit"] == ["1", "2"]
    assert produce(default)["content_identity"] == legacy_result["content_identity"]
    assert produce(director)["content_identity"] != director_result["content_identity"]
    assert requests[0] == requests[2]
    assert requests[1] != requests[3]

    path = chapter / "step01_audit.json"
    path.write_text(json.dumps(legacy_result), encoding="utf-8")
    assert reusable(default) == legacy_result
    path.write_text(json.dumps(director_result), encoding="utf-8")
    assert reusable(director) is None
    assert fa.last_reuse_miss()["key"] == "semantic_standard"

    # Same semantic contract under a new deterministic standard: reuse the
    # receipt unchanged, rerun/publish the deterministic receipt separately.
    path.write_text(json.dumps(legacy_result), encoding="utf-8")
    audit_bytes = path.read_bytes()
    new_fp = "f" * 16
    monkeypatch.setattr(quality_issues, "RULE_SOURCE_FINGERPRINT", new_fp)
    assert produce(default)["content_identity"] == legacy_result["content_identity"]
    assert requests[0] == requests[-1] and reusable(default) == legacy_result
    quality = attach_gate_metadata(
        {"status": "PASS", "blocking": False, "rule_source_fingerprint": new_fp},
        default, stage="step01.quality_gate")
    qp = chapter / "step01_quality.json"
    qp.write_text(json.dumps(quality), encoding="utf-8")
    require_semantic_gate(qp, path, default, stage="step01")
    assert path.read_bytes() == audit_bytes

    # An unbound or semantically stale receipt cannot use that shortcut.
    unbound = dict(legacy_result)
    unbound.pop("semantic_standard")
    path.write_text(json.dumps(unbound), encoding="utf-8")
    assert reusable(default) is None
    with pytest.raises(QualityGateError, match="fingerprint mismatch"):
        require_semantic_gate(qp, path, default, stage="step01")


def test_incremental_source_change_reaudits_whole_chapter():
    from shared.shot_ledger import audit_inputs_hash, build_ledger, current_semantic_identity, plan_incremental

    script = _script(4)
    identity = current_semantic_identity(script)
    ledger = build_ledger(script, [], rule_fingerprint="fp", semantic_identity=identity,
                          audit_inputs=audit_inputs_hash("original", {"facts": [1]}))
    cases = [audit_inputs_hash("original", {"facts": [1]}),
             audit_inputs_hash("different", {"facts": [1]}),
             audit_inputs_hash("original", {"facts": [2]})]
    for i, source in enumerate(cases):
        scope = plan_incremental(ledger, script, semantic_identity=identity, audit_inputs=source)
        assert scope["to_audit"] == (["1", "2", "3", "4"] if i else [])
