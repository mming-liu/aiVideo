# -*- coding: utf-8 -*-
"""成对目标校验与修复通道端到端提交测试（Phase 1 整镜替换版，无网络）."""
from __future__ import annotations

import json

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


def test_repair_cap_defaults_to_the_channels_global_not_a_hardcoded_16k(monkeypatch):
    import step01_script_gen.main as m

    monkeypatch.delenv("REPAIR_MAX_OUTPUT_TOKENS", raising=False)
    assert m._repair_max_output_tokens() is None
    monkeypatch.setenv("REPAIR_MAX_OUTPUT_TOKENS", "16000")
    assert m._repair_max_output_tokens() == 16000
    monkeypatch.setenv("REPAIR_MAX_OUTPUT_TOKENS", "abc")
    assert m._repair_max_output_tokens() is None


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


def test_completion_chain_commits_through_the_real_repair_and_commit_entries(
    a3_commit_env, monkeypatch  # noqa: F811
):
    import step01_script_gen.main as m

    _holder, svc = _a3_patch(monkeypatch)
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
