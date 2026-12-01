# -*- coding: utf-8 -*-
"""交接批次 2：前章身份核验、否定与拾回时序、隔离暂存携带前章交接（零模型、匿名样本）。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from step01_script_gen import chapter_handoff as ch  # noqa: E402


def _e(name, *, on=True, pose="站立", props=None, states=None):
    return {"name": name, "on_screen": on, "pose": pose, "props": list(props or []),
            "states": list(states or []), "support": {}, "position": "画中", "gaze_target": "画下"}


def _shot(index, *, location="湾", ff, lf, motion="前2秒：甲乙对峙", ff_desc="甲乙对峙",
          lf_desc="甲退后"):
    return {"index": index, "location": location, "motion_desc": motion, "ff_desc": ff_desc,
            "lf_desc": lf_desc, "prompt": "", "keyframes": [],
            "frame_layouts": {"ff": ff, "lf": lf, "kfs": []}}


def _write_prior(root: Path, *, index=1, revision="rev-a", commit_revision=None,
                 commit_status="COMMITTED", with_commit=True) -> Path:
    prior = root / "chapter_001"
    prior.mkdir(parents=True)
    script = {"shots": [_shot(1, ff=[_e("甲", props=["玉佩"])], lf=[_e("甲", props=["玉佩"])])]}
    handoff = ch.export_handoff(script, chapter_index=index, revision=revision,
                                rule_fingerprint="f")
    (prior / ch.HANDOFF_FILENAME).write_text(json.dumps(handoff, ensure_ascii=False),
                                             encoding="utf-8")
    if with_commit:
        (prior / ch.FORMAL_COMMIT_FILENAME).write_text(json.dumps({
            "status": commit_status,
            "script_revision": commit_revision if commit_revision is not None else revision,
        }, ensure_ascii=False), encoding="utf-8")
    cur = root / "chapter_002"
    cur.mkdir()
    return cur


# ---------------------------------------------------------------------------
# 2.1 前章身份核验
# ---------------------------------------------------------------------------
def test_handoff_with_wrong_chapter_index_is_mismatch_negative(tmp_path):
    cur = _write_prior(tmp_path, index=99)
    info = ch.load_prior_handoff(cur)
    assert info["status"] == "mismatch" and "章号" in info["reason"]
    problems = ch.handoff_gate_problems(_shot_script(), cur)
    assert [p["code"] for p in problems] == ["handoff_prior_mismatch"]
    assert problems[0]["severity"] == "visual_risk"


def test_handoff_with_stale_revision_is_mismatch_negative(tmp_path):
    cur = _write_prior(tmp_path, revision="stale", commit_revision="rev-current")
    info = ch.load_prior_handoff(cur)
    assert info["status"] == "mismatch" and "修订号" in info["reason"]
    assert ch.handoff_gate_problems(_shot_script(), cur)[0]["code"] == "handoff_prior_mismatch"


def test_prior_commit_not_committed_is_mismatch_negative(tmp_path):
    cur = _write_prior(tmp_path, commit_status="BLOCK")
    assert ch.load_prior_handoff(cur)["status"] == "mismatch"


def test_matching_identity_is_loaded_positive(tmp_path):
    cur = _write_prior(tmp_path, revision="rev-a", commit_revision="rev-a")
    info = ch.load_prior_handoff(cur)
    assert info["status"] == "loaded" and info["reason"] == ""
    assert ch.handoff_gate_problems(_shot_script(), cur) == []


def test_prior_without_commit_manifest_checks_chapter_index_only_positive(tmp_path):
    cur = _write_prior(tmp_path, with_commit=False)
    assert ch.load_prior_handoff(cur)["status"] == "loaded"


def _shot_script():
    return {"shots": [_shot(1, ff=[_e("乙")], lf=[_e("乙")])]}


# ---------------------------------------------------------------------------
# 2.4 否定与时序
# ---------------------------------------------------------------------------
def test_negated_death_is_not_recorded_as_dead_negative():
    script = {"shots": [_shot(1, ff=[_e("甲", states=["尚未死去"])],
                              lf=[_e("甲", states=["尚未死去"])])]}
    handoff = ch.export_handoff(script, chapter_index=1, revision="r", rule_fingerprint="f")
    assert handoff["characters"]["甲"]["alive"] is True


def test_affirmed_death_is_recorded_as_dead_positive():
    script = {"shots": [_shot(1, ff=[_e("甲", states=["已死去"])],
                              lf=[_e("甲", states=["已死去"])])]}
    handoff = ch.export_handoff(script, chapter_index=1, revision="r", rule_fingerprint="f")
    assert handoff["characters"]["甲"]["alive"] is False


def _lost_handoff():
    return {"schema": ch.HANDOFF_SCHEMA, "chapter_index": 1, "script_revision": "r",
            "rule_source_fingerprint": "f", "characters": {}, "lost_props": ["玉佩"],
            "scene_tail": {"location": "", "present": []}}


def test_negated_reacquire_does_not_exempt_lost_prop_negative():
    """「未能拾回玉佩」是否定句，首帧持有玉佩必须拦截。"""
    script = {"shots": [_shot(1, ff=[_e("甲", props=["玉佩"])], lf=[_e("甲", props=["玉佩"])],
                              ff_desc="甲未能拾回玉佩")]}
    codes = [p["code"] for p in ch.check_entry_detailed(_lost_handoff(), script)]
    assert "lost_prop_reappears" in codes


def test_reacquire_after_opening_frame_does_not_exempt_negative():
    """拾回只发生在后续动作（motion）或尾帧，首帧已持有玉佩：仍须拦截。"""
    script = {"shots": [_shot(1, ff=[_e("甲", props=["玉佩"])], lf=[_e("甲", props=["玉佩"])],
                              ff_desc="甲立于岸边", motion="前2秒：甲拾起玉佩")]}
    codes = [p["code"] for p in ch.check_entry_detailed(_lost_handoff(), script)]
    assert "lost_prop_reappears" in codes


def test_affirmed_reacquire_in_opening_frame_is_exempt_positive():
    script = {"shots": [_shot(1, ff=[_e("甲", props=["玉佩"])], lf=[_e("甲", props=["玉佩"])],
                              ff_desc="甲已拾起玉佩")]}
    codes = [p["code"] for p in ch.check_entry_detailed(_lost_handoff(), script)]
    assert "lost_prop_reappears" not in codes


# ---------------------------------------------------------------------------
# 2.2 隔离暂存携带前章交接与提交清单
# ---------------------------------------------------------------------------
def _formal_tree(tmp_path: Path, *, with_prior=True):
    out = tmp_path / "output" / "novel" / "part_01_x"
    prior = out / "chapter_001"
    cur = out / "chapter_002"
    cur.mkdir(parents=True)
    prior.mkdir(parents=True)
    if with_prior:
        handoff = ch.export_handoff(_shot_script(), chapter_index=1, revision="rev-a",
                                    rule_fingerprint="f")
        (prior / ch.HANDOFF_FILENAME).write_text(json.dumps(handoff, ensure_ascii=False),
                                                 encoding="utf-8")
        (prior / ch.FORMAL_COMMIT_FILENAME).write_text(json.dumps(
            {"status": "COMMITTED", "script_revision": "rev-a"}, ensure_ascii=False),
            encoding="utf-8")
    (cur / "script_result.json").write_text(json.dumps(_shot_script(), ensure_ascii=False),
                                            encoding="utf-8")
    return cur


def test_stage_chapter_copies_prior_handoff_and_commit_positive(tmp_path, monkeypatch):
    from tools import production_context as pc
    cur = _formal_tree(tmp_path)
    stage_root = tmp_path / "stage"
    monkeypatch.setenv("PRODUCTION_CONTEXT_STAGING", str(stage_root))
    root, staging, _script = pc._stage_chapter({"formal_chapter": str(cur)})
    staged_prior = root / pc._chapter_rel(ch.prior_chapter_dir(cur))
    assert (staged_prior / ch.HANDOFF_FILENAME).is_file()
    assert (staged_prior / ch.FORMAL_COMMIT_FILENAME).is_file()
    # 暂存根内的前章身份可被门禁核对（与正式章一致）
    assert ch.load_prior_handoff(root / pc._chapter_rel(cur))["status"] == "loaded"


def test_stage_chapter_without_formal_prior_stays_fail_closed_negative(tmp_path, monkeypatch):
    from tools import production_context as pc
    cur = _formal_tree(tmp_path, with_prior=False)
    monkeypatch.setenv("PRODUCTION_CONTEXT_STAGING", str(tmp_path / "stage"))
    root, _staging, _script = pc._stage_chapter({"formal_chapter": str(cur)})
    assert ch.load_prior_handoff(root / pc._chapter_rel(cur))["status"] == "missing"


def test_candidate_stage_uses_formal_prior_source_positive(tmp_path, monkeypatch):
    """候选目录自身没有前章：预检经 prior_source_dir 指向正式前章，不得误报 missing。"""
    from tools import production_context as pc
    formal = _formal_tree(tmp_path)
    candidate = tmp_path / "cand" / "chapter_002"
    candidate.mkdir(parents=True)
    (candidate / "script_result.json").write_text(json.dumps(_shot_script(), ensure_ascii=False),
                                                  encoding="utf-8")
    monkeypatch.setenv("PRODUCTION_CONTEXT_STAGING", str(tmp_path / "stage"))
    root, _staging, _script = pc._stage_chapter({
        "formal_chapter": str(candidate),
        "prior_source_dir": str(ch.prior_chapter_dir(formal)),
    })
    assert ch.load_prior_handoff(root / pc._chapter_rel(candidate))["status"] == "loaded"
