"""WP2 + WP4 + WP5 regression tests: entity reconciliation, duration budget, repair stop-classification."""
from __future__ import annotations

import json
from types import SimpleNamespace

from shared.character_bank import CharacterBank
from step01_script_gen.character_identity import reconcile_candidate_characters_with_bank
from step01_script_gen.orchestrator.commit import assess_duration_budget
from step01_script_gen.orchestrator import repair_round as rr
from step01_script_gen.quality_issues import Issue
from tests.step01_script_gen.test_repair_acceptance import _shot


def test_wp2_reconcile_candidate_characters_with_bank_recovers_missing_and_new(tmp_path):
    baseline = CharacterBank(str(tmp_path / "base.json"))
    baseline.register_character("甲", "剑眉星目", "玄色劲装", 1)

    candidate = CharacterBank(str(tmp_path / "cand.json"))
    candidate.register_character("甲", "剑眉星目", "玄色劲装", 1)

    script = {
        "characters": [
            {"identifier": "水中刺客", "static_features": "眼神冷厉", "dynamic_features": "黑色水靠"},
        ],
        "shots": [
            {
                "index": 1,
                "frame_layouts": {
                    "ff": [
                        {"name": "甲", "presence": "present", "on_screen": True},
                        {"name": "水中刺客", "presence": "present", "on_screen": True},
                    ],
                    "lf": [],
                },
            }
        ],
    }
    # Pre-extraction missed both 甲 and 水中刺客
    synced, diff = reconcile_candidate_characters_with_bank(
        script, [], candidate, chapter_num=1, baseline_bank=baseline,
    )
    by_id = {c["identifier"]: c for c in synced}
    assert "甲" in by_id and by_id["甲"]["is_new"] is False
    assert "水中刺客" in by_id and by_id["水中刺客"]["is_new"] is True
    assert candidate.has_character("水中刺客")
    assert set(diff["added_from_script"]) == {"甲", "水中刺客"}


def test_wp4_assess_duration_budget_distinguishes_reclaimable_vs_infeasible():
    # 203s total: 17 voiced shots (total 143s) + 10 silent shots (6s each = 60s, reclaimable 30s)
    # excess = 33s > reclaimable 30s -> infeasible (shortfall 3.0s)
    shots_203 = [
        {"index": i, "duration_sec": 143.0 / 17.0, "narration_segment": "台词", "speech": {"windows": [{"start": 0.0, "end": 3.0, "text": "台词"}]}}
        for i in range(1, 18)
    ] + [
        {"index": i, "duration_sec": 6.0, "narration_segment": "", "speech": {"windows": []}}
        for i in range(18, 28)
    ]
    b_bad = assess_duration_budget({"shots": shots_203}, max_sec=170.0)
    assert b_bad["feasible"] is False
    assert b_bad["total_sec"] == 203.0
    assert b_bad["reclaimable_sec"] == 30.0
    assert b_bad["shortfall_sec"] == 3.0

    # 192.5s total with 30s reclaimable -> feasible (excess 22.5s <= 30s)
    shots_192 = [
        {"index": i, "duration_sec": 132.5 / 17.0, "narration_segment": "台词", "speech": {"windows": [{"start": 0.0, "end": 3.0, "text": "台词"}]}}
        for i in range(1, 18)
    ] + [
        {"index": i, "duration_sec": 6.0, "narration_segment": "", "speech": {"windows": []}}
        for i in range(18, 28)
    ]
    b_ok = assess_duration_budget({"shots": shots_192}, max_sec=170.0)
    assert b_ok["feasible"] is True
    assert b_ok["shortfall_sec"] == 0.0


def test_wp5_round_stop_classification_and_group_deferral_continues_to_other_targets(monkeypatch):
    script = {"shots": [_shot(1), _shot(2)]}
    calls = []

    def collect(s, *_):
        issues = []
        if s["shots"][0].get("prompt") != "fixed_1":
            issues.append(Issue("a", "hard", "defect 1", shot_id=1, field_path="prompt").to_dict())
        if s["shots"][1].get("prompt") != "fixed_2":
            issues.append(Issue("a", "hard", "defect 2", shot_id=2, field_path="prompt").to_dict())
        return {"issues": issues, "shots": {}}

    def generate(req):
        calls.append(req.user_prompt)
        # Round 1: only shot_1 is picked (max_shots=1 simulated via monkeypatch) -> returns empty replacements
        if len(calls) == 1:
            return SimpleNamespace(success=True, text=json.dumps({"shot_replacements": []}), usage={})
        # Round 2: shot_2 is picked after shot_1 is deferred -> fixes shot_2
        fixed_2 = dict(script["shots"][1], prompt="fixed_2")
        return SimpleNamespace(
            success=True,
            text=json.dumps({"shot_replacements": [{"shot_id": "2", "shot": fixed_2}]}, ensure_ascii=False),
            usage={},
        )

    monkeypatch.setattr(rr._msc, "_collect_repair_warnings", collect)
    monkeypatch.setattr(rr._mrt, "create_service", lambda *_: SimpleNamespace(generate=generate))
    monkeypatch.setattr(rr._mrc, "_REPAIR_MAX_SHOTS_PER_ROUND", 1)

    diag = []
    out = rr._repair_shot_warnings(script, "", max_rounds=2, repair_diag=diag)
    assert len(calls) == 2
    assert out["shots"][1]["prompt"] == "fixed_2"
    stops = [d for d in diag if d.get("kind") == "round_stop_classification"]
    assert stops and stops[0]["stop_reason"] == "no_patch_returned"


def test_wp2_p01_skips_narrator_and_unfeatured_hallucinated_names(tmp_path):
    bank = CharacterBank(str(tmp_path / "bank.json"))
    bank.register_character("甲", "剑眉星目", "玄色劲装", 1)

    script = {
        "characters": [
            {"identifier": "甲", "static_features": "剑眉星目", "dynamic_features": "玄色劲装"},
        ],
        "shots": [
            {
                "index": 1,
                "frame_layouts": {
                    "ff": [
                        {"name": "甲", "presence": "present", "on_screen": True},
                        {"name": "幻觉错字乙", "presence": "present", "on_screen": True},
                    ],
                    "lf": [],
                },
                "speech": {
                    "windows": [
                        {"speaker": "旁白", "text": "夜色渐深。", "start": 0.0, "end": 2.0},
                        {"speaker": "narrator", "text": "风起。", "start": 2.0, "end": 3.0},
                    ]
                },
            }
        ],
    }
    synced, diff = reconcile_candidate_characters_with_bank(script, [], bank, chapter_num=1)
    idents = {c["identifier"] for c in synced}
    assert "旁白" not in idents and not bank.has_character("旁白")
    assert "narrator" not in idents and not bank.has_character("narrator")
    assert "幻觉错字乙" not in idents and not bank.has_character("幻觉错字乙")
    assert diff["unregistered_missing"] == ["幻觉错字乙"]


def test_wp5_p11_unauthorized_field_rejected_still_defers_picked_group(monkeypatch):
    script = {"shots": [_shot(1), _shot(2)]}
    calls = []

    def collect(s, *_):
        issues = []
        if s["shots"][0].get("prompt") != "fixed_1":
            issues.append(Issue("a", "hard", "defect 1", shot_id=1, field_path="prompt").to_dict())
        if s["shots"][1].get("prompt") != "fixed_2":
            issues.append(Issue("a", "hard", "defect 2", shot_id=2, field_path="prompt").to_dict())
        return {"issues": issues, "shots": {}}

    def generate(req):
        calls.append(req.user_prompt)
        if len(calls) == 1:
            # Unauthorized updates field triggers rejected_by_validation with applied_tids=[]
            return SimpleNamespace(
                success=True,
                text=json.dumps({"shot_replacements": [{"shot_id": "1", "updates": {"narration_segment": "篡改台词"}}]}, ensure_ascii=False),
                usage={},
            )
        fixed_2 = dict(script["shots"][1], prompt="fixed_2")
        return SimpleNamespace(
            success=True,
            text=json.dumps({"shot_replacements": [{"shot_id": "2", "shot": fixed_2}]}, ensure_ascii=False),
            usage={},
        )

    monkeypatch.setattr(rr._msc, "_collect_repair_warnings", collect)
    monkeypatch.setattr(rr._mrt, "create_service", lambda *_: SimpleNamespace(generate=generate))
    monkeypatch.setattr(rr._mrc, "_REPAIR_MAX_SHOTS_PER_ROUND", 1)

    diag = []
    out = rr._repair_shot_warnings(script, "", max_rounds=2, repair_diag=diag)
    assert len(calls) == 2
    assert out["shots"][1]["prompt"] == "fixed_2"


def test_wp5_p0b_max_rounds_1_emits_group_deferred_for_outer_commit_loop(monkeypatch):
    """P0-B: commit.py calls _repair_shot_warnings(..., max_rounds=1); group_deferred must still emit."""
    script = {"shots": [_shot(1), _shot(2)]}

    def collect(s, *_):
        return {
            "issues": [
                Issue("a", "hard", "defect 1", shot_id=1, field_path="prompt").to_dict(),
                Issue("a", "hard", "defect 2", shot_id=2, field_path="prompt").to_dict(),
            ],
            "shots": {},
        }

    def generate(req):
        return SimpleNamespace(success=True, text=json.dumps({"shot_replacements": []}), usage={})

    monkeypatch.setattr(rr._msc, "_collect_repair_warnings", collect)
    monkeypatch.setattr(rr._mrt, "create_service", lambda *_: SimpleNamespace(generate=generate))
    monkeypatch.setattr(rr._mrc, "_REPAIR_MAX_SHOTS_PER_ROUND", 1)

    diag = []
    rr._repair_shot_warnings(script, "", max_rounds=1, repair_diag=diag)
    deferred = [d for d in diag if d.get("kind") == "group_deferred"]
    assert deferred and deferred[0]["targets"] == ["shot_1"]


def test_group_deferred_excludes_replacement_missing_targets(monkeypatch):
    """P1-1: group_deferred must only defer submitted targets, not replacement_missing peers."""
    script = {"shots": [_shot(1), _shot(2), _shot(3)]}

    def collect(s, *_):
        return {
            "issues": [
                Issue("a", "hard", "defect 1", shot_id=1, field_path="prompt").to_dict(),
                Issue("a", "hard", "defect 2", shot_id=2, field_path="prompt").to_dict(),
                Issue("a", "hard", "defect 3", shot_id=3, field_path="prompt").to_dict(),
            ],
            "shots": {},
        }

    calls = []

    def generate(req):
        calls.append(req)
        # Round 1 picks shot_1 & shot_2, but only returns an invalid patch for shot_1 (shot_2 is replacement_missing).
        if len(calls) == 1:
            return SimpleNamespace(
                success=True,
                text=json.dumps({"shot_replacements": [{"id": "shot_1", "unauthorized_field": "x"}]}),
                usage={},
            )
        return SimpleNamespace(success=True, text=json.dumps({"shot_replacements": []}), usage={})

    monkeypatch.setattr(rr._msc, "_collect_repair_warnings", collect)
    monkeypatch.setattr(rr._mrt, "create_service", lambda *_: SimpleNamespace(generate=generate))
    monkeypatch.setattr(rr._mrc, "_REPAIR_MAX_SHOTS_PER_ROUND", 2)

    diag = []
    rr._repair_shot_warnings(script, "", max_rounds=2, repair_diag=diag)
    deferred = [d for d in diag if d.get("kind") == "group_deferred"]
    assert deferred and deferred[0]["targets"] == ["shot_1"]
    assert "shot_2" in deferred[0]["remaining_untried"]
