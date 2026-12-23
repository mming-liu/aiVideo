"""Offline regression tests for R8 Batch 3 (R8-08..R8-10 & P2-2)."""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path

import pytest

from step01_script_gen.plan_carrier_repair import apply_carrier_repair
from step01_v2.production import DIRECTOR_IR_BLOCKED_FILENAME, run_v2_chapter_pipeline
from step01_v2.repair import _compact_frame_evidence
from tests.step01_v2.test_chapter import _director2


def _fresh_director2():
    ir, plan = _director2()
    return deepcopy(ir), deepcopy(plan)


def test_r8_08_compact_frame_evidence_preserves_orig_index_and_source_path():
    projected_shot = {
        "frame_layouts": {
            "ff": [
                {"id": "a0", "name": "甲", "on_screen": False},
                {"id": "a1", "name": "乙", "on_screen": False},
                {"id": "a2", "name": "丙", "on_screen": True},
            ]
        },
        "frame_prop_states": {
            "lf": [
                {"id": "p0", "label": "茶杯", "holder": "甲"},
                {"id": "p1", "label": "令牌", "holder": "乙"},
            ]
        },
        "director_prop_availability": [
            {"id": "p0", "label": "茶杯"},
            {"id": "p1", "label": "令牌"},
        ],
    }
    snapshot = deepcopy(projected_shot)
    compacted = _compact_frame_evidence(projected_shot, {"a1", "p1"})
    assert projected_shot == snapshot

    ff_rows = compacted["frame_layouts"]["ff"]
    assert [(r["id"], r["orig_index"], r["source_path"]) for r in ff_rows] == [
        ("a1", 1, "frame_layouts.ff[1]"),
        ("a2", 2, "frame_layouts.ff[2]"),
    ]
    lf_props = compacted["frame_prop_states"]["lf"]
    assert [(r["id"], r["orig_index"], r["source_path"]) for r in lf_props] == [
        ("p1", 1, "frame_prop_states.lf[1]"),
    ]
    avail = compacted["director_prop_availability"]
    assert [(r["id"], r["orig_index"], r["source_path"]) for r in avail] == [
        ("p1", 1, "director_prop_availability[1]"),
    ]


def test_r8_09_apply_carrier_repair_blocks_unauthorized_event_rebind():
    answer = {
        "events": [
            {"summary": "ev1", "beats": [{"text": "b1", "voice_text": "甲说"}]},
            {"summary": "ev2", "beats": [{"text": "b2", "voice_text": "乙说"}]},
        ],
        "facts": [
            {"claim": "事实1", "carrier": "voice", "event": 1, "beat": 1},
        ],
    }
    diag = {
        "eligible": True,
        "kind": "binding_error",
        "targets": [{"fact_idx0": 0, "fact_index": 1, "event": 1, "beat": 1, "kind": "binding_error"}],
        "target_events": [1],
    }

    # 1. Rebinding top-level event to unauthorized event 2 must be rejected.
    bad_top = {
        "fact_edits": [{"fact_index": 1, "carrier": "voice", "event": 2, "beat": 1}],
        "beat_voice_edits": [],
        "unfixable": [],
    }
    new_ans, probs = apply_carrier_repair(answer, bad_top, diag)
    assert new_ans is None
    assert any(p["code"] == "carrier_repair_scope_violation" for p in probs)

    # 2. Rebinding carriers entry to unauthorized event 2 must be rejected.
    bad_carrier = {
        "fact_edits": [
            {
                "fact_index": 1,
                "carrier": "voice",
                "event": 1,
                "beat": 1,
                "carriers": [{"event": 1, "beat": 1}, {"event": 2, "beat": 1}],
            }
        ],
        "beat_voice_edits": [],
        "unfixable": [],
    }
    new_ans2, probs2 = apply_carrier_repair(answer, bad_carrier, diag)
    assert new_ans2 is None
    assert any(p["code"] == "carrier_repair_scope_violation" for p in probs2)

    # 3. Authorized event 1 binding succeeds.
    good = {
        "fact_edits": [
            {"fact_index": 1, "carrier": "voice", "event": 1, "beat": 1, "carriers": [{"event": 1, "beat": 1}]}
        ],
        "beat_voice_edits": [],
        "unfixable": [],
    }
    ok_ans, ok_probs = apply_carrier_repair(answer, good, diag)
    assert ok_ans is not None
    assert ok_probs == []


def test_r8_09_frozen_plan_reports_replan_required_without_silent_replace(tmp_path: Path):
    ir, plan = _fresh_director2()

    def stub_commit(candidate, *_args, **_kwargs):
        return candidate, {
            "status": "BLOCK",
            "revision": "rev-blocked",
            "replan_requests": [
                {
                    "code": "FACT_MISSING",
                    "shot_id": 1,
                    "responsibility_layer": "plan_repair",
                    "message": "missing required fact in frozen plan",
                }
            ],
        }

    res = run_v2_chapter_pipeline(
        identity=ir["identity"],
        novel_text="测试原文",
        chapter_dir=tmp_path,
        plan=plan,
        author_fn=lambda **_kw: deepcopy(ir),
        compile_patch_fn=lambda _pkt: {"abstain": True},
        commit_fn=stub_commit,
        replan_limit=2,
        verify_next_handoff=False,
    )
    assert res["status"] == "BLOCK"
    assert res["replan_rounds"] == 0
    assert res["replan_required_in_frozen_mode"] is True
    assert len(res["replan_requests"]) == 1


def test_r8_10_atomic_publish_rolls_back_formal_and_v2_artifacts_on_fault(tmp_path: Path):
    ir, plan = _fresh_director2()
    # Pre-existing formal file to verify exact byte restoration on rollback.
    script_file = tmp_path / "script_result.json"
    commit_file = tmp_path / "step01_commit.json"
    orig_script_bytes = b'{"status":"PREVIOUS_GOOD"}\n'
    script_file.write_bytes(orig_script_bytes)

    def stub_commit(candidate, *_args, **kwargs):
        # Simulate commit_cb writing formal files inside PublishTransaction and invoking post_publish_hook.
        from shared.publish_txn import PublishTransaction

        hook = kwargs.get("post_publish_hook")
        with PublishTransaction(tmp_path) as txn:
            script_file.write_bytes(b'{"status":"NEW_CORRUPT"}\n')
            commit_file.write_bytes(b'{"script_revision":"rev-bad"}\n')
            summary = {"status": "COMMITTED", "revision": "rev-bad"}
            if callable(hook):
                hook(chapter_dir=tmp_path, saved_script=candidate, revision="rev-bad", summary=summary)
            txn.commit()
        return candidate, summary

    with pytest.raises(Exception):
        run_v2_chapter_pipeline(
            identity=ir["identity"],
            novel_text="测试原文",
            chapter_dir=tmp_path,
            plan=plan,
            author_fn=lambda **_kw: deepcopy(ir),
            compile_patch_fn=lambda _pkt: {"abstain": True},
            commit_fn=stub_commit,
            verify_next_handoff=True,  # build_bound_handoff will fail on dummy formal files -> triggers rollback
        )

    assert script_file.read_bytes() == orig_script_bytes
    assert not commit_file.exists()
    assert not (tmp_path / "director_ir.json").exists()
    assert not (tmp_path / "director_handoff.json").exists()
    assert (tmp_path / DIRECTOR_IR_BLOCKED_FILENAME).is_file()
