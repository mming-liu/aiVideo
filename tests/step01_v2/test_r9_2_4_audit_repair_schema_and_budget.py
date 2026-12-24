"""Offline regression tests for Step01 V2 R9.2.4 (AUDIT_REPAIR_PROMPT event schema & pre/post-audit budget isolation)."""
from __future__ import annotations

from step01_v2.repair import AUDIT_REPAIR_PROMPT, DirectorRepair
from tests.step01_v2._factories import fresh_director2


def test_r9_2_4_audit_repair_prompt_includes_exact_event_schema():
    """AUDIT_REPAIR_PROMPT must specify nested to:{space_id,region_id}, basis, and op contracts matching compiler.py."""
    assert '"op":"enter"|"move"' in AUDIT_REPAIR_PROMPT
    assert '"to":{"space_id":' in AUDIT_REPAIR_PROMPT
    assert '"region_id":' in AUDIT_REPAIR_PROMPT
    assert '"basis":' in AUDIT_REPAIR_PROMPT
    assert '"op":"exit"' in AUDIT_REPAIR_PROMPT
    assert '"op":"move_vehicle"' in AUDIT_REPAIR_PROMPT
    assert '"op":"set_prop"' in AUDIT_REPAIR_PROMPT


def test_r9_2_4_pre_audit_repair_does_not_exhaust_post_audit_quota():
    """V2-R1 pre-audit abstain/reject calls use pre_audit_repair_limit and leave post-audit audit_limit intact."""
    ir, plan = fresh_director2()
    seen_calls: list[dict] = []

    def _audit_patch(packet):
        seen_calls.append(packet)
        if len(seen_calls) <= 2:
            # Simulate pre-audit abstain + bad patch exhausting pre_audit_repair_limit=2.
            return {"abstain": True} if len(seen_calls) == 1 else {"operations": [{"path": "bad", "value": 1}]}
        # Post-audit group call must still be allowed to execute.
        allowed = packet.get("allowed_updates") or []
        for path in allowed:
            if path.endswith("visual_note"):
                return {"operations": [{"path": path, "value": "post-audit-fixed"}]}
        return {"abstain": True}

    repair = DirectorRepair(
        ir,
        plan,
        request_compile_patch=lambda _pkt: {"abstain": True},
        request_audit_patch=_audit_patch,
        audit_limit=2,
        pre_audit_repair_limit=2,
    )
    compiled = repair.compile_initial()
    from shared.quality_gate import compute_script_revision

    rev = compiled.get("revision") or compute_script_revision(compiled)
    pre_blocking = [
        {
            "code": "VISUAL_DETAIL",
            "severity": "blocking",
            "shot_id": 1,
            "entity_id": "ent_a",
            "field_path": "ff_desc",
            "source_revision": rev,
            "repair_targets": [{"shot_id": 1, "field_path": "ff_desc"}],
        },
        {
            "code": "VISUAL_DETAIL",
            "severity": "blocking",
            "shot_id": 2,
            "entity_id": "ent_b",
            "field_path": "ff_desc",
            "source_revision": rev,
            "repair_targets": [{"shot_id": 2, "field_path": "ff_desc"}],
        },
    ]

    # Run pre-audit repair groups: consumes pre_audit_calls=2, NOT audit_calls.
    _pre_res, pre_outcomes = repair.repair_audit_groups(
        compiled, pre_blocking, round_no=0, require_source_revision=True, pre_audit=True,
    )
    assert repair.pre_audit_calls == 2
    assert repair.audit_calls == 0
    assert len(pre_outcomes) == 2

    # Post-audit repair groups still have full audit_limit=2 and succeed.
    post_res, post_outcomes = repair.repair_audit_groups(
        compiled, pre_blocking, round_no=1, require_source_revision=True, pre_audit=False,
    )
    assert post_res is not None
    assert repair.audit_calls == 2
    assert [o["status"] for o in post_outcomes] == ["accepted", "accepted"]
