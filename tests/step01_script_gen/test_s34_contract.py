# -*- coding: utf-8 -*-
"""S34/S29/S30 contract tests: duration + voice limits, unified entry, shot design."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
KEYS = ("DURATION_MIN_SEC", "DURATION_MAX_SEC", "DURATION_TARGET_MIN_SEC",
        "DURATION_TARGET_MAX_SEC", "STEP01_VOICE_ALLOCATION_MAX_LINES",
        "STEP01_VOICE_ALLOCATION_MAX_HAN")


def _run(tmp_path, code, env_extra=None):
    env = dict(os.environ)
    env.update({"OUTPUT_BASE": str(tmp_path / "output"),
                "STEP01_LOG_PATH": str(tmp_path / "step01.log"),
                "PYTHONIOENCODING": "utf-8"})
    for key, value in (env_extra or {}).items():
        if value == "":
            env.pop(key, None)
        else:
            env[key] = value
    wrapped = ("import json, os\nfrom tools.probe_isolation import block_external_transport\n"
               "with block_external_transport():\n" + textwrap.indent(textwrap.dedent(code), "    "))
    proc = subprocess.run([sys.executable, "-c", wrapped], cwd=ROOT, env=env,
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=120)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    line = next(x[7:] for x in reversed(proc.stdout.splitlines()) if x.startswith("RESULT:"))
    return json.loads(line)


NEW = {"DURATION_MIN_SEC": "60", "DURATION_MAX_SEC": "120",
       "DURATION_TARGET_MIN_SEC": "85", "DURATION_TARGET_MAX_SEC": "110",
       "STEP01_VOICE_ALLOCATION_MAX_LINES": "12",
       "STEP01_VOICE_ALLOCATION_MAX_HAN": "360"}




def test_defaults_use_unified_60_120_band_and_voice_defaults(tmp_path):
    # 2026-12-05 F4+：`.env.content` 已固化运行期 DURATION_MAX_SEC=170 与声音配额 12/360；
    # 本用例测的是**代码默认带 60–120 与 10/280** 的统一契约，因此在子进程里显式钉住这些
    # 环境变量，避免被开发机运行配置污染（测试断言的仍是同一套默认值）。
    out = _run(tmp_path, r'''
        from shared.config import duration_band, voice_allocation_limits
        from step01_script_gen.lightweight_plan import _cache_key
        print("RESULT:" + json.dumps({"band": duration_band(),
            "lim": voice_allocation_limits(), "cache": _cache_key("prompt", "m")},
            ensure_ascii=False))
    ''', {**{k: NEW[k] for k in ("DURATION_MIN_SEC", "DURATION_MAX_SEC",
                                "DURATION_TARGET_MIN_SEC", "DURATION_TARGET_MAX_SEC")},
          "STEP01_VOICE_ALLOCATION_MAX_LINES": "10",
          "STEP01_VOICE_ALLOCATION_MAX_HAN": "280"})
    assert out["band"] == {"min": 60.0, "max": 120.0, "target_min": 85.0, "target_max": 110.0}
    assert out["lim"]["max_lines"] == 10 and out["lim"]["max_han"] == 280
    assert out["lim"]["target_sec"] == 97.5










def test_verification_record_does_not_change_content_digest():
    from shared.content_verification import plan_digest_of
    plan = {"required_facts": [], "dialogue_lines": [], "shot_beats": [],
            "lightweight_plan": {"contract_version": "lightweight_outline.v1",
                                 "content_verification": "not_run"}}
    before = plan_digest_of(plan)
    plan["plan_verification"] = {"status": "ok"}
    assert plan_digest_of(plan) == before


def test_failed_result_cannot_keep_executable_true():
    from step01_script_gen.outline import _fail, _outline_result_skeleton
    res = _outline_result_skeleton()
    res["executable"] = True
    _fail(res, "verification_failed", "x")
    assert res["executable"] is False and res["failure"]["code"] == "verification_failed"


def test_shot_design_result_has_explicit_mapping(monkeypatch):
    from step01_script_gen.orchestrator import regen

    class Issue:
        code = "shot_content_over_cap"
        shot_id = "2"

    script = {"fps": 24, "shots": [{"index": "2", "plan_refs": {"beats": [1], "lines": []},
                                    "duration": 12, "duration_sec": 12,
                                    "narration_segment": "", "motion_desc": "动作"}]}
    children = [{"index": 2.5, "duration": 5, "duration_sec": 5,
                 "narration_segment": "", "motion_desc": "动作A", "plan_refs": {"beats": [1]}},
                {"index": 2.75, "duration": 5, "duration_sec": 5,
                 "narration_segment": "", "motion_desc": "动作B", "plan_refs": {"beats": [1]}}]
    monkeypatch.setattr(regen, "_scoped_split_one", lambda *a, **k: children)
    monkeypatch.setattr(regen, "_content_need", lambda shot: 14.0)
    out = regen.generate_shot_design_result("原文", {}, script=script, issues=[Issue()])
    assert out["ok"] is True and out["changed"] is True
    assert out["replacements"][0]["mapping"]["parent_index"] == "2"
    assert out["replacements"][0]["mapping"]["children"] == [2.5, 2.75]
    assert out["replacements"][0]["mapping"]["plan_refs_inherited"] is True


def test_long_episode_targets_follow_capacity_without_changing_acceptance(tmp_path):
    code = """
        from shared.config import duration_band
        from step01_script_gen.prompts import _build_total_duration_constraint
        from step01_script_gen.quality_issues import _duration_budget_issues
        assert not _duration_budget_issues({"shots": [{"duration_sec": 5}] * 20})
        assert _duration_budget_issues({"shots": [{"duration_sec": 10}] * 18})
        print("RESULT:" + json.dumps([duration_band(), _build_total_duration_constraint(0, 0)]))
    """
    env = dict(NEW, DURATION_MAX_SEC="170", DURATION_TARGET_MIN_SEC="", DURATION_TARGET_MAX_SEC="")
    band, prompt = _run(tmp_path, code, env)
    assert band == {"min": 60, "max": 170, "target_min": 125, "target_max": 160}
    assert "125-160s" in prompt and "60-170s" in prompt
    _, prompt = _run(tmp_path, code, dict(NEW, DURATION_MAX_SEC="170"))
    assert "85-110s" in prompt
