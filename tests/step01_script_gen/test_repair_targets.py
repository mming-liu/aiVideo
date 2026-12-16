# -*- coding: utf-8 -*-
"""成对目标校验与修复通道端到端提交测试（Phase 1 整镜替换版，无网络）."""
from __future__ import annotations

import json

import pytest

from shared.quality_gate import (
    compute_script_revision,
    require_semantic_gate,
    verify_step01_commit_manifest,
)
from step01_script_gen.repair_fields import _target_id_of, validate_repair_targets
from tests.step01_script_gen._repair_test_helpers import (  # noqa: F401
    A3ChainService as _A3ChainService,
    a3_chain_script as _a3_chain_script,
    a3_commit_env,  # noqa: F401
    a3_delete_phantom as _a3_delete_phantom,
    a3_has_phantom as _a3_has_phantom,
    a3_patch as _a3_patch,
    a3_shot_id as _a3_shot_id,
    complete_shot as _complete_shot,
)


def test_repair_cap_defaults_to_16k_and_respects_lower_channel_cap(monkeypatch):
    import step01_script_gen.main as m

    monkeypatch.delenv("REPAIR_MAX_OUTPUT_TOKENS", raising=False)
    assert m._repair_max_output_tokens() == 16384
    monkeypatch.setenv("REPAIR_MAX_OUTPUT_TOKENS", "16000")
    assert m._repair_max_output_tokens() == 16000
    monkeypatch.setenv("REPAIR_MAX_OUTPUT_TOKENS", "abc")
    assert m._repair_max_output_tokens() == 16384
    monkeypatch.setattr(m, "_channel_text_max_tokens", lambda: 8192)
    assert m._repair_max_output_tokens() == 8192


def test_validate_repair_targets_checks_shot_and_path():
    shots = {"shot_5": _complete_shot(5)}
    valid, rejected = validate_repair_targets(
        [
            {"shot_id": "5", "field_path": "ff_desc"},
            {"shot_id": "5", "field_path": "nonexistent_leaf"},
            {"shot_id": "99", "field_path": "prompt"},
        ],
        shots,
    )
    assert valid == [{"shot_id": "5", "field_path": "ff_desc"}]
    assert len(rejected) == 2
    assert _target_id_of("shot5") == "shot_5"


@pytest.mark.parametrize("explicit_null", [False, True])
def test_completion_chain_commits_through_the_real_repair_and_commit_entries(
    a3_commit_env, monkeypatch, explicit_null  # noqa: F811
):
    import step01_script_gen.main as m

    _holder, svc = _a3_patch(monkeypatch)
    if explicit_null:
        original_audit = svc._audit_payload

        def with_null():
            payload = original_audit()
            for rec in payload["issues"]:
                rec["repair_targets"] = None
            return payload

        monkeypatch.setattr(svc, "_audit_payload", with_null)
    script, summary = m._commit_step01_outputs(_a3_chain_script(), "")

    assert "audit" in svc.kinds and "completion" in svc.kinds and "repair" in svc.kinds
    assert summary["status"] == "COMMITTED", summary.get("detail") or summary
    assert not _a3_has_phantom(script)

    for n in ("script_result.json", "step01_quality.json", "step01_audit.json", "step01_commit.json"):
        assert (a3_commit_env / n).is_file(), n
    disk = json.loads((a3_commit_env / "script_result.json").read_text(encoding="utf-8"))
    man = verify_step01_commit_manifest(a3_commit_env, disk, stage="step01")
    assert man["status"] == "COMMITTED"
    assert man["script_revision"] == compute_script_revision(disk)
    require_semantic_gate(
        a3_commit_env / "step01_quality.json",
        a3_commit_env / "step01_audit.json",
        disk,
        stage="step01",
    )

# 独立故事对照：重要答复影响接下来的决定，不能由问句或泛化动作代替。
_BRIDGE_NOVEL = "值班员问：“侧门开了么？”同事回答：“还没，等许可。”值班员收回了钥匙。"


def _planning_audit_record(shot_id, field_path, **changes):
    return {
        "code": "FACT_MISSING", "severity": "blocking", "shot_id": shot_id,
        "frame_id": "", "entity_id": "", "field_path": field_path,
        "evidence": "", "impact": "源文的答复未被选入冻结计划。",
        # 不靠 minimal_fix 的语言或措辞判断可修性。
        "minimal_fix": "Revisit the source selection.",
        "repair_targets": [], **changes,
    }


def _watch_repair(monkeypatch, m):
    from step01_script_gen.orchestrator import repair_round

    original = repair_round._repair_shot_warnings
    seen = []

    def capture(script, novel_text, **kwargs):
        row = {"issues": [item.to_dict() for item in kwargs["audit_issues"]],
               "diag": kwargs["repair_diag"]}
        seen.append(row)
        return original(script, novel_text, **kwargs)

    monkeypatch.setattr(m, "_repair_shot_warnings", capture)
    return seen


def _assert_planning_block(chapter, summary, *, shot_id, field_path):
    assert summary["status"] == "BLOCK", summary.get("detail")
    manifest = json.loads((chapter / "step01_commit.json").read_text(encoding="utf-8"))
    assert manifest["status"] == "BLOCK"
    assert not (chapter / "script_result.json").exists()
    for records in (summary["blocking"], manifest["blocking"]):
        planning = [r for r in records if r["code"] == "model_audit_FACT_MISSING"]
        assert len(planning) == 1, records
        rec = planning[0]
        assert str(rec["shot_id"]) == shot_id and rec["field_path"] == field_path
        assert rec["severity"] in ("hard", "visual_risk", "blocking")
        assert rec["repair_targets"] == [] and rec["repairable"] is False
        assert not rec.get("_downgraded_locked_only")


@pytest.mark.parametrize("field_path", ["narration_segment", "subtitle", "motion_desc"])
def test_planning_blocker_survives_real_audit_and_commit_without_repair(
    a3_commit_env, monkeypatch, field_path,  # noqa: F811
):
    import step01_script_gen.main as m

    monkeypatch.setenv("AUDIT_PARSE_RETRIES", "1")
    monkeypatch.setenv("AUDIT_TARGET_COMPLETION_MAX", "8")
    _holder, svc = _a3_patch(monkeypatch)
    script = _a3_chain_script()
    script["shots"][0] = _a3_delete_phantom(script["shots"][0])
    sid = _a3_shot_id(script)
    monkeypatch.setattr(svc, "_audit_payload",
                        lambda: {"issues": [_planning_audit_record(sid, field_path)]})
    watched = _watch_repair(monkeypatch, m)

    _, summary = m._commit_step01_outputs(script, _BRIDGE_NOVEL)
    _assert_planning_block(a3_commit_env, summary, shot_id=sid, field_path=field_path)
    assert svc.kinds == ["audit"], "显式空列表不得触发补全或修复请求"
    # WP1: non-repairable planning blockers short-circuit with 0 repair rounds instead of wasting shot repair
    assert len(watched) == 0
    assert summary["repair_outcome"] == "unroutable_responsibility"


@pytest.mark.parametrize("same_shot", [False, True])
def test_planning_blocker_does_not_consume_deterministic_repair_or_vanish_on_verify(
    a3_commit_env, monkeypatch, same_shot,  # noqa: F811
):
    import step01_script_gen.main as m
    from step01_script_gen.quality_issues import Issue, RULE_VERSION

    _holder, svc = _a3_patch(monkeypatch)
    script = _a3_chain_script()
    sid = _a3_shot_id(script)
    if not same_shot:
        script["shots"].append(_complete_shot(int(sid) + 1))
    planning_sid = sid if same_shot else str(script["shots"][1]["index"])
    field_path = "motion_desc"
    planning = _planning_audit_record(planning_sid, field_path, impact="upstream_fact_missing")

    def quality(candidate, *args, **kwargs):
        if not _a3_has_phantom(candidate):
            return [], False, RULE_VERSION
        return [Issue(
            "spatial_presence_missing", "visual_risk", "出镜表中有多余条目。",
            shot_id=sid, field_path="frame_layouts.kfs[0]",
            repair_targets=[{"shot_id": sid, "field_path": "frame_layouts.kfs[0]"}],
            repairable=True,
        )], False, RULE_VERSION

    monkeypatch.setattr(m, "collect_structured_issues", quality)
    monkeypatch.setattr(svc, "_audit_payload",
                        lambda: {"issues": [planning] if svc.kinds.count("audit") == 1 else []})
    watched = _watch_repair(monkeypatch, m)
    real_generate = svc.generate
    repair_requests = []

    def capture(req):
        if "shot_replacements" in req.user_prompt:
            repair_requests.append(req)
        return real_generate(req)

    monkeypatch.setattr(svc, "generate", capture)
    updated, summary = m._commit_step01_outputs(script, _BRIDGE_NOVEL)
    assert not _a3_has_phantom(updated), summary.get("detail")
    _assert_planning_block(a3_commit_env, summary, shot_id=planning_sid, field_path=field_path)
    assert svc.kinds == ["audit", "repair", "audit"]
    assert len(repair_requests) == 1
    combined = repair_requests[0].user_prompt + str(repair_requests[0].user_inputs)
    assert "upstream_fact_missing" not in combined, "同一镜有可修问题时也不喂入上游阻断"
    schedules = [r for w in watched for r in w["diag"] if r.get("kind") == "repair_schedule"]
    assert [r["picked"] for r in schedules] == [[f"shot_{sid}"]]


@pytest.mark.parametrize("field_path", ["narration_segment", "subtitle"])
@pytest.mark.parametrize("declaration", ["absent", "null", "locked_pair"])
def test_legacy_locked_only_requests_still_downgrade_and_commit(
    a3_commit_env, monkeypatch, field_path, declaration,  # noqa: F811
):
    import step01_script_gen.main as m

    monkeypatch.setenv("AUDIT_TARGET_COMPLETION_MAX", "0")
    _holder, svc = _a3_patch(monkeypatch)
    script = _a3_chain_script()
    script["shots"][0] = _a3_delete_phantom(script["shots"][0])
    sid = _a3_shot_id(script)
    issue = _planning_audit_record(sid, field_path)
    if declaration == "absent":
        issue.pop("repair_targets")
    elif declaration == "locked_pair":
        issue["repair_targets"] = [{"shot_id": sid, "field_path": field_path}]
        issue["field_path"] = "motion_desc"  # 观察字段不是额外授权。
    else:
        issue["repair_targets"] = None
    monkeypatch.setattr(svc, "_audit_payload", lambda: {"issues": [issue]})

    _, summary = m._commit_step01_outputs(script, _BRIDGE_NOVEL)
    assert summary["status"] == "COMMITTED", summary.get("detail")
    payload = json.loads((a3_commit_env / "step01_audit.json").read_text(encoding="utf-8"))
    assert payload["issues"][0]["severity"] == "warning"
    assert payload["issues"][0].get("_downgraded_locked_only") is True
    assert svc.kinds == ["audit"]


@pytest.mark.parametrize("targets, repairable", [([], True), ([{"shot_id": "5", "field_path": "prompt"}], False)])
def test_repair_round_respects_either_existing_no_authority_signal(
    a3_commit_env, monkeypatch, targets, repairable,  # noqa: F811
):
    import step01_script_gen.main as m

    _holder, svc = _a3_patch(monkeypatch)
    script = _a3_chain_script()
    sid = _a3_shot_id(script)
    script["shots"][0] = _a3_delete_phantom(script["shots"][0])
    diag = []
    issue = _planning_audit_record(sid, "prompt",
                                  code="model_audit_FACT_MISSING", severity="visual_risk",
                                  message="upstream fact missing", repair_targets=targets,
                                  repairable=repairable)
    result = m._repair_shot_warnings(script, _BRIDGE_NOVEL, audit_issues=[issue], max_rounds=1,
                                     repair_diag=diag)
    assert result == script and not svc.kinds and not diag
