"""Duration configuration and consumer identity, isolated before module imports.

All baseline inputs are constructed here. External frozen chapter replays (the
historical replay tool has been removed in Wave 2.4) are reported separately.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import textwrap

import pytest

ROOT = Path(__file__).resolve().parents[2]
DEFAULT = {"min": 60, "max": 90, "target_min": 70, "target_max": 80}
EXTENDED = {"min": 60, "max": 120, "target_min": 105, "target_max": 115}
KEYS = ("DURATION_MIN_SEC", "DURATION_MAX_SEC", "DURATION_TARGET_MIN_SEC", "DURATION_TARGET_MAX_SEC")


def _process(tmp_path, code, band=DEFAULT, overrides=None, *, check=True):
    env = dict(os.environ)
    env.update(dict(zip(KEYS, map(str, band.values()))))
    env.update({"OUTPUT_BASE": str(tmp_path / "output"), "PYTHONIOENCODING": "utf-8",
                "STEP01_LOG_PATH": str(tmp_path / "step01.log"),
                "VOICE_ADAPTATION_ENABLED": "1", "CANDIDATE_EARLY_STOP": "1",
                "CANDIDATE_EARLY_STOP_MAX_SHOTS": "20", "CANDIDATE_EARLY_STOP_SCORE": "95"})
    env.update(overrides or {})
    wrapped = ("import json, os\nfrom pathlib import Path\n"
               "from tools.probe_isolation import block_external_transport\n"
               "with block_external_transport():\n" + textwrap.indent(textwrap.dedent(code), "    "))
    result = subprocess.run([sys.executable, "-c", wrapped], cwd=ROOT, env=env,
                            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90)
    if not check:
        return result
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(next(line[7:] for line in reversed(result.stdout.splitlines()) if line.startswith("RESULT:")))


@pytest.mark.parametrize("overrides,variable", [
    ({"DURATION_MAX_SEC": ""}, "DURATION_MAX_SEC"),
    ({"DURATION_MAX_SEC": "nonsense"}, "DURATION_MAX_SEC"),
    ({"DURATION_MAX_SEC": "nan"}, "DURATION_MAX_SEC"),
    ({"DURATION_MAX_SEC": "inf"}, "DURATION_MAX_SEC"),
    ({"DURATION_MAX_SEC": "-1"}, "DURATION_MAX_SEC"),
    ({"DURATION_MIN_SEC": "100"}, "DURATION_MIN_SEC"),
    ({"DURATION_TARGET_MIN_SEC": "81"}, "DURATION_TARGET_MIN_SEC"),
    ({"DURATION_TARGET_MAX_SEC": "91"}, "DURATION_TARGET_MAX_SEC"),
])
def test_invalid_configuration_fails_before_side_effects(tmp_path, overrides, variable):
    result = _process(tmp_path, "import shared.config", overrides=overrides, check=False)
    assert result.returncode != 0
    assert variable in result.stderr
    assert not (tmp_path / "output").exists()




@pytest.mark.parametrize("band", [DEFAULT, EXTENDED])
def test_gate_manifest_and_audit_identity(tmp_path, band):
    result = _process(tmp_path, r'''
        import copy
        from shared.config import duration_band, duration_band_matches
        from shared.quality_gate import (attach_gate_metadata, compute_script_revision, require_gate,
            require_semantic_gate, build_step01_commit_manifest, verify_step01_commit_manifest,
            write_step01_commit_manifest, QualityGateError)
        from step01_script_gen import main as m
        from step01_script_gen.quality_issues import RULE_SOURCE_FINGERPRINT, RULE_VERSION
        root = Path(os.environ["OUTPUT_BASE"])
        root.mkdir(parents=True, exist_ok=True)
        s = {"shots": [{"index": 9, "duration_sec": 75, "narration_segment": ""}]}
        q = attach_gate_metadata({"status": "PASS", "blocking": False,
            "rule_source_fingerprint": RULE_SOURCE_FINGERPRINT}, s, stage="step01.quality_gate")
        a = {**m._final_audit_metadata(s), "status": "ok", "issues": []}
        def write(name, obj):
            (root/name).write_text(json.dumps(obj), encoding="utf-8")
        write("script_result.json", s)
        write("step01_quality.json", q)
        write("step01_audit.json", a)
        manifest = build_step01_commit_manifest(run_id="fixture", created_at="fixture",
            revision=compute_script_revision(s), rule_source_fingerprint=RULE_SOURCE_FINGERPRINT,
            rule_version=RULE_VERSION, audit_scope=a["audit_scope"], chapter_dir=root)
        write_step01_commit_manifest(root, manifest)
        require_semantic_gate(root/"step01_quality.json", root/"step01_audit.json", s)
        verify_step01_commit_manifest(root, s)
        rejected = []
        for name, original, validate in (
            ("step01_quality.json", q, lambda: require_gate(root/"step01_quality.json", s, stage="step02a")),
            ("step01_audit.json", a, lambda: require_semantic_gate(root/"step01_quality.json", root/"step01_audit.json", s)),
            ("step01_commit.json", manifest, lambda: verify_step01_commit_manifest(root, s)),
        ):
            for mutation in ("wrong", "missing", "null", "blank", "wrong_type"):
                bad = copy.deepcopy(original)
                if mutation == "missing":
                    bad.pop("duration_band")
                else:
                    bad["duration_band"] = {"wrong": {"min": 60, "max": 91, "target_min": 70, "target_max": 80},
                                             "null": None, "blank": "", "wrong_type": {"min": "60", "max": 120, "target_min": 105, "target_max": 115}}[mutation]
                write(name, bad)
                try:
                    validate()
                except QualityGateError as exc:
                    assert "duration_band" in str(exc)
                    rejected.append([name, mutation])
                else:
                    assert mutation == "missing" and duration_band()["max"] == 90
                write(name, original)
        assert m._memoizable_final_audit({**a, "duration_band": None}) is None
        m.CHAPTER_DIR = root
        assert m._reusable_final_audit(s) is not None
        bad_a = {**a, "duration_band": {"min": 60, "max": 91, "target_min": 70, "target_max": 80}}
        write("step01_audit.json", bad_a)
        assert m._reusable_final_audit(s) is None
        m._record_audit_diag(a, phase="fixture", round_index=0)
        print("RESULT:" + json.dumps({"band": duration_band(), "manifest_band": manifest["duration_band"],
            "audit_band": a["duration_band"], "rejected": rejected}))
    ''', band, {"AUDIT_TEXT_PROVIDER": "", "AUDIT_TEXT_MODEL": ""})
    assert result["band"] == result["manifest_band"] == result["audit_band"] == band
    assert len(result["rejected"]) == (12 if band == DEFAULT else 15)


