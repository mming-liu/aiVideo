"""R11 WP0: unified production plan admission & offline frozen runner tests.

Content-agnostic controlled fixtures; zero dependency on `.tmp/` or `output/`.
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

from shared.content_verification import plan_digest_of
from shared.plan_cache import plan_digest as v2_plan_digest
from step01_v2.production import admit_production_plan, prepare_frozen_plan

ROOT = Path(__file__).resolve().parents[2]
RUNNER = ROOT / "tools" / "run_step01_from_verified_plan.py"


def _controlled_fixture():
    from step01_script_gen import lightweight_plan as lp

    line1 = "门闩响了一声，甲说：“箱子还在原处。”"
    novel = (
        f"{line1}\n乙点头转身，把灯移到桌角。"
        "\n丙推门进来，看了一眼桌角，又把窗帘拉上。"
    )
    answer = {
        "characters": ["甲", "乙", "丙"],
        "emotional_arc": "试探 → 确认 → 警觉",
        "climax": "确认箱子仍在原处",
        "end_hook": "丙拉上窗帘",
        "omittable": [],
        "fatal_victims": [],
        "events": [
            {
                "summary": "甲乙确认箱子位置",
                "beats": [
                    {
                        "text": "门闩响了一声，甲开口说话",
                        "purpose": "确认箱子还在原处",
                        "source": line1,
                        "voice_kind": "dialogue",
                        "voice_text": "箱子还在原处。",
                        "speaker": "甲",
                        "voice_delivery": "spoken",
                    },
                    {
                        "text": "乙点头转身把灯移到桌角",
                        "purpose": "交代乙移动灯具",
                        "source": "乙点头转身，把灯移到桌角。",
                        "voice_kind": "none",
                        "voice_text": "",
                        "speaker": "",
                        "voice_delivery": "narration",
                    },
                ],
            },
            {
                "summary": "丙进屋拉上窗帘",
                "beats": [
                    {
                        "text": "丙推门进来，看了一眼桌角，又把窗帘拉上",
                        "purpose": "引出悬念",
                        "source": "丙推门进来，看了一眼桌角，又把窗帘拉上。",
                        "voice_kind": "none",
                        "voice_text": "",
                        "speaker": "",
                        "voice_delivery": "narration",
                    },
                ],
            },
        ],
        "facts": [
            {
                "claim": "甲说箱子还在原处。",
                "evidence": line1,
                "event": 1,
                "beat": 1,
                "carrier": "voice",
            },
            {
                "claim": "乙把灯移到桌角。",
                "evidence": "乙点头转身，把灯移到桌角。",
                "event": 1,
                "beat": 2,
                "carrier": "visual",
            },
            {
                "claim": "丙推门进来把窗帘拉上。",
                "evidence": "丙推门进来，看了一眼桌角，又把窗帘拉上。",
                "event": 2,
                "beat": 1,
                "carrier": "visual",
            },
        ],
    }
    plan, probs = lp.build_plan(answer, novel)
    assert not probs, probs
    return novel, plan


def test_admit_production_plan_accepts_valid_frozen_plan():
    novel, plan = _controlled_fixture()
    nsha = hashlib.sha256(novel.encode("utf-8")).hexdigest()
    psha = v2_plan_digest(plan)
    bundle = admit_production_plan(
        plan,
        novel,
        expected_plan_sha256=psha,
        expected_novel_sha256=nsha,
        expected_scope={"book_name": "测试卷", "book_index": 1, "chapter": 1},
    )
    assert bundle["admitted"] is True
    assert bundle["plan_sha256"] == psha
    assert bundle["novel_sha256"] == nsha
    assert bundle["executability_problems"] == []
    assert len(bundle["beats"]) == 3
    assert len(bundle["voice_index"]) == 1


@pytest.mark.parametrize("tamper", ["novel", "plan_sha", "scope", "missing_voice_text"])
def test_admit_production_plan_rejects_mismatched_inputs(tamper: str):
    novel, plan = _controlled_fixture()
    nsha = hashlib.sha256(novel.encode("utf-8")).hexdigest()
    psha = v2_plan_digest(plan)
    scope = {"book_name": "测试卷", "book_index": 1, "chapter": 1}

    if tamper == "novel":
        with pytest.raises(ValueError, match="novel digest mismatch"):
            admit_production_plan(
                plan,
                novel + "\n新增句子。",
                expected_plan_sha256=psha,
                expected_novel_sha256=nsha,
                expected_scope=scope,
            )
    elif tamper == "plan_sha":
        with pytest.raises(ValueError, match="plan digest mismatch"):
            admit_production_plan(
                plan,
                novel,
                expected_plan_sha256="0" * 64,
                expected_novel_sha256=nsha,
                expected_scope=scope,
            )
    elif tamper == "scope":
        plan["chapter_index"] = 2
        with pytest.raises(ValueError, match="scope mismatch"):
            admit_production_plan(
                plan,
                novel,
                expected_plan_sha256=v2_plan_digest(plan),
                expected_novel_sha256=nsha,
                expected_scope=scope,
            )
    else:
        bad_plan = json.loads(json.dumps(plan))
        bad_plan["dialogue_lines"][0] = bad_plan["dialogue_lines"][0].replace("箱子还在原处。", "原文本不存在的台词。")
        with pytest.raises(ValueError, match="acceptance gate"):
            admit_production_plan(
                bad_plan,
                novel,
                expected_plan_sha256=v2_plan_digest(bad_plan),
                expected_novel_sha256=nsha,
                expected_scope=scope,
            )


def test_prepare_frozen_plan_uses_strict_admission_when_bound(tmp_path: Path):
    novel, plan = _controlled_fixture()
    plan_file = tmp_path / "frozen_plan.json"
    plan_file.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
    nsha = hashlib.sha256(novel.encode("utf-8")).hexdigest()
    psha = v2_plan_digest(plan)

    bundle = prepare_frozen_plan(
        novel,
        preset_plan_path=plan_file,
        expected_plan_sha256=psha,
        expected_novel_sha256=nsha,
        expected_scope={"book_name": "测试卷", "book_index": 1, "chapter": 1},
    )
    assert bundle["admitted"] is True
    assert bundle["executability_problems"] == []

    # Unexecutable / mismatched digest must be rejected
    with pytest.raises(ValueError, match="digest mismatch"):
        prepare_frozen_plan(
            novel,
            preset_plan_path=plan_file,
            expected_plan_sha256="f" * 64,
            expected_novel_sha256=nsha,
        )


def test_runner_v2_frozen_plan_dry_run_zero_sends(tmp_path: Path):
    novel, plan = _controlled_fixture()
    novel_path = tmp_path / "ch1.txt"
    novel_path.write_text(novel, encoding="utf-8")
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
    out_dir = tmp_path / "run_out"
    manifest = {
        "candidate": {
            "path": str(plan_path),
            "sha256": hashlib.sha256(plan_path.read_bytes()).hexdigest(),
        },
        "novel": {
            "path": str(novel_path),
            "sha256": hashlib.sha256(novel_path.read_bytes()).hexdigest(),
            "digest": hashlib.sha256(novel.encode("utf-8")).hexdigest(),
        },
        "plan_digest": plan_digest_of(plan),
        "v2_plan_sha256": v2_plan_digest(plan),
        "scope": {
            "novel_name": "测试小说",
            "book_index": 1,
            "book_name": "测试卷",
            "chapter": 1,
        },
        "budget": {"min": 60, "max": 170, "target_min": 60, "target_max": 150},
        "strategy": {"HOOK_ENABLED": False, "GAP_ANALYSIS_ENABLED": False},
        "channel": {"provider": "agent_plan", "model": "deepseek-v4.1-flash"},
    }
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")

    proc = subprocess.run(
        [
            sys.executable, "-B", str(RUNNER),
            "--input-manifest", str(manifest_path),
            "--output-base", str(out_dir),
            "--engine", "v2",
            "--mode", "frozen_plan",
            "--dry-run",
        ],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    run_log = json.loads((out_dir / "run_log.json").read_text(encoding="utf-8"))
    assert run_log["engine"] == "v2"
    assert run_log["mode"] == "frozen_plan"
    assert run_log["dry_run_ok"] is True
    assert run_log["planning_calls"] == 0
    assert run_log["http_attempts"] == 0
    assert run_log["plan_digest"] == v2_plan_digest(plan)
    assert run_log["executability_problems"] == []
    assert run_log["strategy"]["HOOK_ENABLED"] is False


def test_runner_v2_frozen_plan_rejects_mismatched_cache_plan(tmp_path: Path):
    novel, plan = _controlled_fixture()
    novel_path = tmp_path / "ch1.txt"
    novel_path.write_text(novel, encoding="utf-8")
    tampered = json.loads(json.dumps(plan))
    tampered["climax"] = "被篡改的高潮"
    plan_path = tmp_path / "stale_plan.json"
    plan_path.write_text(json.dumps(tampered, ensure_ascii=False), encoding="utf-8")
    out_dir = tmp_path / "run_out_bad"
    manifest = {
        "candidate": {
            "path": str(plan_path),
            "sha256": hashlib.sha256(plan_path.read_bytes()).hexdigest(),
        },
        "novel": {
            "path": str(novel_path),
            "sha256": hashlib.sha256(novel_path.read_bytes()).hexdigest(),
            "digest": hashlib.sha256(novel.encode("utf-8")).hexdigest(),
        },
        "plan_digest": plan_digest_of(plan),
        "v2_plan_sha256": v2_plan_digest(plan),
        "scope": {
            "novel_name": "测试小说",
            "book_index": 1,
            "book_name": "测试卷",
            "chapter": 1,
        },
        "budget": {"min": 60, "max": 170, "target_min": 60, "target_max": 150},
        "channel": {"provider": "agent_plan", "model": "deepseek-v4.1-flash"},
    }
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")

    proc = subprocess.run(
        [
            sys.executable, "-B", str(RUNNER),
            "--input-manifest", str(manifest_path),
            "--output-base", str(out_dir),
            "--engine", "v2",
            "--mode", "frozen_plan",
            "--dry-run",
        ],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert proc.returncode != 0
    assert "v2_plan_sha256 不符" in (proc.stdout + proc.stderr)


def test_runner_v1_frozen_plan_overrides_env_engine_v2(tmp_path: Path):
    import os

    novel, plan = _controlled_fixture()
    novel_path = tmp_path / "ch1.txt"
    novel_path.write_text(novel, encoding="utf-8")
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
    out_dir = tmp_path / "run_out_v1"
    manifest = {
        "candidate": {
            "path": str(plan_path),
            "sha256": hashlib.sha256(plan_path.read_bytes()).hexdigest(),
        },
        "novel": {
            "path": str(novel_path),
            "sha256": hashlib.sha256(novel_path.read_bytes()).hexdigest(),
            "digest": hashlib.sha256(novel.encode("utf-8")).hexdigest(),
        },
        "plan_digest": plan_digest_of(plan),
        "v2_plan_sha256": v2_plan_digest(plan),
        "scope": {
            "novel_name": "测试小说",
            "book_index": 1,
            "book_name": "测试卷",
            "chapter": 1,
        },
        "budget": {"min": 60, "max": 170, "target_min": 60, "target_max": 150},
        "strategy": {"HOOK_ENABLED": False, "GAP_ANALYSIS_ENABLED": False},
        "channel": {"provider": "agent_plan", "model": "deepseek-v4.1-flash"},
    }
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")

    env = dict(os.environ, STEP01_ENGINE="v2")
    proc = subprocess.run(
        [
            sys.executable, "-B", str(RUNNER),
            "--input-manifest", str(manifest_path),
            "--output-base", str(out_dir),
            "--engine", "v1",
            "--mode", "frozen_plan",
            "--dry-run",
        ],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    run_log = json.loads((out_dir / "run_log.json").read_text(encoding="utf-8"))
    assert run_log["engine"] == "v1"
    assert run_log["planning_calls"] == 0
    assert run_log["dry_run_ok"] is True


def _dur_voice_rows(count: int, *, estimated_ms: int, beat_count: int) -> dict:
    """Synthetic plan bundle rows in the shape produced by authoring_voice_index()."""
    rows = [
        {
            "id": f"N{idx}",
            "kind": "narration",
            "delivery": "narration",
            "speaker_name": "",
            "text": "旁白" * 4,
            "symbol_count": 8,
            "estimated_full_duration_ms": estimated_ms,
            "beats": [idx + 1],
        }
        for idx in range(count)
    ]
    return {"beats": [f"节拍{i}" for i in range(beat_count)], "voice_index": rows}


def test_plan_duration_floor_blocks_when_pure_voice_exceeds_ceiling(monkeypatch):
    from step01_v2 import production as prod_mod

    monkeypatch.setattr(prod_mod, "_effective_duration_limits", lambda: (170.0, 15.0))
    # 20 voices * (8500 + 500 start allowance + 300 window margin) = 186000ms > 170000ms.
    bundle = _dur_voice_rows(20, estimated_ms=8500, beat_count=20)
    problems = prod_mod.validate_plan_executability(bundle)
    floor_problems = [p for p in problems if p["code"] == "plan_voice_floor_exceeds_ceiling"]
    assert len(floor_problems) == 1
    issue = floor_problems[0]
    assert issue["responsibility"] == "planning_layer"
    assert issue["voice_floor_ms"] == 186000
    assert issue["chapter_ceiling_ms"] == 170000
    assert issue["deficit_ms"] == 16000
    assert issue["voice_count"] == 20
    assert issue["voice_window_count"] == 20
    assert not any(p["code"] == "plan_silent_beat_budget_infeasible" for p in problems)


def test_plan_duration_floor_blocks_dense_silent_beats(monkeypatch):
    from step01_v2 import production as prod_mod

    monkeypatch.setattr(prod_mod, "_effective_duration_limits", lambda: (100.0, 15.0))
    # 10 * (8700 + 800) = 95000ms / 100000ms = 95% > 90%, with 2 silent beats.
    ratio_bundle = _dur_voice_rows(10, estimated_ms=8700, beat_count=12)
    ratio_problems = [
        p for p in prod_mod.validate_plan_executability(ratio_bundle)
        if p["code"] == "plan_silent_beat_budget_infeasible"
    ]
    assert len(ratio_problems) == 1
    ratio_issue = ratio_problems[0]
    assert ratio_issue["voice_floor_ms"] == 95000
    assert ratio_issue["chapter_ceiling_ms"] == 100000
    assert ratio_issue["remaining_budget_ms"] == 5000
    assert ratio_issue["silent_beat_count"] == 2
    assert ratio_issue["voice_floor_ratio_bp"] == 9500
    assert ratio_issue["ratio_over_90"] is True
    assert ratio_issue["merge_half_infeasible"] is False

    # 8 * (10450 + 800) = 90000ms (exactly 90%, not over), 8 silent beats,
    # remaining 10000ms < ceil(8/2)*3500 = 14000ms -> still blocked.
    merge_bundle = _dur_voice_rows(8, estimated_ms=10450, beat_count=16)
    merge_problems = [
        p for p in prod_mod.validate_plan_executability(merge_bundle)
        if p["code"] == "plan_silent_beat_budget_infeasible"
    ]
    assert len(merge_problems) == 1
    merge_issue = merge_problems[0]
    assert merge_issue["voice_floor_ms"] == 90000
    assert merge_issue["remaining_budget_ms"] == 10000
    assert merge_issue["silent_beat_count"] == 8
    assert merge_issue["voice_floor_ratio_bp"] == 9000
    assert merge_issue["ratio_over_90"] is False
    assert merge_issue["merge_half_infeasible"] is True
    assert merge_issue["merge_half_silent_floor_ms"] == 14000
    assert merge_issue["max_silent_shots"] == 2


def test_plan_voice_floor_budget_splits_on_legal_spans_and_counts_margins():
    from math import ceil

    from step01_script_gen.timecode import _estimate_duration
    from step01_v2.production import plan_voice_floor_budget

    text = "甲" * 20 + "。"
    spans = [[0, 12], [12, len(text)]]
    bundle = {
        "beats": ["节拍1"],
        "voice_index": [{
            "id": "N1",
            "delivery": "narration",
            "speaker_name": "",
            "text": text,
            "beats": [1],
            "legal_split_spans": spans,
            "must_split_across_shots": True,
            "min_shots": 2,
        }],
    }
    metrics = plan_voice_floor_budget(bundle)
    expected = (
        sum(ceil(float(_estimate_duration(text[s:e]) or 0.0) * 1000) for s, e in spans)
        + 500
        + 2 * 300
    )
    assert metrics["voice_count"] == 1
    assert metrics["voice_window_count"] == 2
    assert metrics["voice_floor_ms"] == expected
    assert metrics["silent_beat_count"] == 0
    assert prod_validate_floor(bundle) == []


def prod_validate_floor(bundle: dict) -> list:
    from step01_v2.production import validate_plan_executability

    return [
        p for p in validate_plan_executability(bundle)
        if p["code"].startswith("plan_voice_floor") or p["code"] == "plan_silent_beat_budget_infeasible"
    ]
