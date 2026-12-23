"""Offline regression tests for Step01 V2 R9.1.2 (UNKNOWN_SPEAKER diag, plan speaker precheck, exception call_counters)."""
from __future__ import annotations

from copy import deepcopy

import pytest

from step01_v2 import chapter as chapter_mod
from step01_v2 import production as prod_mod
from step01_v2.compiler import SpatialIrError
from tests.step01_v2._factories import fresh_director2


def test_r9_1_2_unknown_speaker_error_names_voice_ref_and_speaker():
    """UNKNOWN_SPEAKER error must include exact missing voice_ref, speaker_name, and registered actor names."""
    ir, plan = fresh_director2()
    # Rename the actor so the spoken voice's speaker_name is no longer registered.
    target_name = ir["actors"][0]["name"]
    ir_bad = deepcopy(ir)
    ir_bad["actors"][0]["name"] = "已改名角色"

    with pytest.raises(SpatialIrError) as exc_info:
        chapter_mod.compile_chapter(ir_bad, plan)

    err = exc_info.value
    assert err.code == "UNKNOWN_SPEAKER"
    msg = str(err)
    assert "voice_ref" in err.path
    assert "registered=" in msg
    assert "已改名角色" in msg
    assert any(tok in msg for tok in (target_name, "D1", "voice"))


def test_r9_1_2_validate_plan_executability_flags_missing_spoken_speaker():
    """delivery='spoken' with empty speaker_name is rejected as plan_spoken_speaker_missing."""
    bundle = {
        "beats": ["节拍1：角色发言"],
        "voice_index": [
            {"id": "D1", "delivery": "spoken", "speaker_name": "", "beats": [1]},
            {"id": "N1", "delivery": "narration", "speaker_name": "", "beats": [1]},
        ],
    }
    problems = prod_mod.validate_plan_executability(bundle)
    codes = [(p["code"], p["entity_id"], p["responsibility"]) for p in problems]
    assert ("plan_spoken_speaker_missing", "D1", "planning_layer") in codes
    assert all(p["entity_id"] != "N1" for p in problems)


def test_r9_1_2_author_failure_attaches_call_counters_without_resumable_candidate(tmp_path):
    """When Author fails before creating any resumable_candidate, exception still carries call_counters."""
    ir, plan = fresh_director2()
    bad_ir = deepcopy(ir)
    # Trigger immediate pre-compile schema/scale error with no resumable candidate.
    bad_ir["actors"][0]["name"] = "未匹配角色"

    with pytest.raises(SpatialIrError) as exc_info:
        prod_mod.run_v2_chapter_pipeline(
            identity=dict(ir["identity"]),
            novel_text="测试正文。",
            chapter_dir=tmp_path,
            plan=plan,
            author_fn=lambda **_kw: deepcopy(bad_ir),
            compile_patch_fn=lambda _pkt: {"abstain": True},
            audit_patch_fn=lambda _pkt: {"abstain": True},
            commit_fn=lambda s, *a, **k: (s, {"status": "BLOCK", "revision": ""}),
            author_retries=0,
            compile_limit=1,
            max_total_calls=5,
            verify_next_handoff=False,
        )

    err = exc_info.value
    cc = getattr(err, "call_counters", None)
    assert isinstance(cc, dict)
    assert cc["author_attempts"] == 1
    assert cc["total_model_calls"] >= 1
    detail = getattr(err, "call_budget_detail", None)
    assert isinstance(detail, dict)
    assert detail["actual_send_calls"] == cc["total_model_calls"]
