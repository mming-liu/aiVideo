"""候选 revision 变化时的逐镜哈希放行判定（零放宽的正反例）。"""
from __future__ import annotations

import copy
import json

from shared.quality_gate import compute_script_revision
from step04_merge.main import _shot_basis_waiver


def _script(prompt_shot4: str = "镜四：船头小憩", prompt_shot5: str = "镜五：仰望星空"):
    shots = [
        {"index": 4, "prompt": prompt_shot4, "duration_sec": 5.0, "narration_segment": ""},
        {"index": 5, "prompt": prompt_shot5, "duration_sec": 6.0, "narration_segment": "甲道：词"},
    ]
    return {"shots": shots, "characters": ["甲"], "hook": None}


def _snapshot(chapter_dir, script):
    snap = chapter_dir / "snapshots" / "ledger_adopt_basis"
    snap.mkdir(parents=True)
    (snap / "script_result.json").write_text(json.dumps(script, ensure_ascii=False), encoding="utf-8")
    return compute_script_revision(script)


def test_unchanged_candidate_shot_is_accepted_against_its_basis(tmp_path):
    basis = _script()
    rev = _snapshot(tmp_path, basis)
    current = copy.deepcopy(basis)
    current["shots"][1]["prompt"] = "镜五已改：饮酒望星"  # 候选不覆盖的镜头变化不影响判定
    ok, evidence = _shot_basis_waiver(tmp_path, rev, {4}, current)
    assert ok is True
    assert evidence["basis_revision"] == rev and evidence["shots"] == [4]


def test_any_change_to_a_covered_shot_is_rejected(tmp_path):
    basis = _script()
    rev = _snapshot(tmp_path, basis)
    current = copy.deepcopy(basis)
    current["shots"][0]["prompt"] = "镜四被改了一个字"
    ok, evidence = _shot_basis_waiver(tmp_path, rev, {4}, current)
    assert ok is False and evidence is None


def test_missing_basis_snapshot_is_rejected(tmp_path):
    basis = _script()
    rev = compute_script_revision(basis)  # 没有任何快照与之对应
    ok, _ = _shot_basis_waiver(tmp_path, rev, {4}, basis)
    assert ok is False


def test_empty_candidate_coverage_is_not_waived(tmp_path):
    basis = _script()
    rev = _snapshot(tmp_path, basis)
    ok, _ = _shot_basis_waiver(tmp_path, rev, set(), basis)
    assert ok is False
