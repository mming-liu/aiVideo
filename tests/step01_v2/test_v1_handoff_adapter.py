"""Offline tests for the generic V1-committed -> V2-initial handoff adapter (V2-P1)."""
from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

import pytest

from step01_v2.compiler import SpatialIrError
from step01_v2.handoff import (
    V1_HANDOFF_SCHEMA,
    build_v1_bound_handoff,
    verify_next_initial_from_v1,
)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write_json(path: Path, obj: dict) -> str:
    raw = json.dumps(obj, ensure_ascii=False, indent=2).encode("utf-8")
    path.write_bytes(raw)
    return _sha256_bytes(raw)


def _seed_v1_chapter(
    chapter_dir: Path,
    *,
    book_name: str = "北境卷",
    book_index: int = 1,
    chapter_index: int = 4,
    revision: str = "rev_v1_ch04_abc",
    fingerprint: str = "fp_current_001",
    v2_source_sha: str | None = None,
    adoption_status: str = "adopted_and_verified",
    characters: dict | None = None,
    lost_props: list[str] | None = None,
    prop_owners: list[dict] | None = None,
) -> dict:
    chapter_dir.mkdir(parents=True, exist_ok=True)
    script = {
        "book_name": book_name,
        "book_index": book_index,
        "chapter_index": chapter_index,
        "shots": [],
    }
    if v2_source_sha is not None:
        script["step01_v2_source_sha256"] = v2_source_sha
    script_sha = _write_json(chapter_dir / "script_result.json", script)
    _write_json(chapter_dir / "step01_quality.json", {"status": "PASS", "rule_source_fingerprint": fingerprint})
    _write_json(chapter_dir / "step01_audit.json", {"status": "ok", "rule_source_fingerprint": fingerprint})
    manifest = {
        "status": "COMMITTED",
        "script_revision": revision,
        "rule_source_fingerprint": fingerprint,
    }
    _write_json(chapter_dir / "step01_commit.json", manifest)
    _write_json(
        chapter_dir / "step01_adoption.json",
        {
            "status": adoption_status,
            "scope": {"book_name": book_name, "book_index": book_index, "chapter": chapter_index},
            "formal_sha256": {"script_result.json": script_sha},
        },
    )
    legacy = {
        "schema": "step01.chapter_handoff/2",
        "chapter_index": chapter_index,
        "script_revision": revision,
        "rule_source_fingerprint": fingerprint,
        "characters": characters
        if characters is not None
        else {
            "角色甲": {
                "alive": True,
                "persistent_states": ["左臂包扎"],
                "carried_props": ["p_token"],
                "pose": "站立",
            },
            "角色乙": {
                "alive": True,
                "persistent_states": [],
                "carried_props": [],
                "pose": "坐于桌旁",
            },
            "角色丙": {
                "alive": False,
                "persistent_states": [],
                "carried_props": [],
                "pose": "仰卧横陈",
            },
        },
        "lost_props": lost_props if lost_props is not None else ["p_key"],
        "scene_tail": {
            "location": "前厅",
            "present": ["角色甲", "角色乙"],
        },
        "persistent_states": {
            "schema": "step01.chapter_persistent_states/1",
            "injuries": [{"character": "角色甲", "state": "左臂包扎"}],
            "vehicles": [],
            "registered_vehicles": [{"name": "木船", "kind": "船", "subtype": "客舟"}],
            "prop_owners": {
                "owners": prop_owners
                if prop_owners is not None
                else [{"prop": "p_token", "owner": "角色甲"}],
            },
            "missing_source": ["spatial_transitions"],
        },
    }
    _write_json(chapter_dir / "chapter_handoff_state.json", legacy)
    return manifest


def _next_v2_source(*, chapter_index: int = 5, actor_c_absent: bool = True,
                    actor_a_absent: bool = False,
                    prop_token_state: dict | None = None,
                    prop_key_state: dict | None = None) -> dict:
    return {
        "schema": "step01.director-chapter/2",
        "identity": {"book_name": "北境卷", "book_index": 1, "chapter_index": chapter_index},
        "plan_sha256": "plan_sha_placeholder",
        "spaces": [{"id": "hall", "kind": "area", "regions": [{"id": "center"}, {"id": "door"}]}],
        "actors": [
            {"id": "a", "name": "角色甲"},
            {"id": "b", "name": "角色乙"},
            {"id": "c", "name": "角色丙"},
        ],
        "props": [
            {"id": "p_token", "label": "令牌"},
            {"id": "p_key", "label": "钥匙"},
        ],
        "initial": {
            "actors": {
                "a": {"state": "absent"} if actor_a_absent else {"space_id": "hall", "region_id": "center"},
                "b": {"space_id": "hall", "region_id": "door"},
                "c": {"state": "absent"} if actor_c_absent else {"space_id": "hall", "region_id": "center"},
            },
            "props": {
                "p_token": prop_token_state or {"state": "held", "actor_id": "a"},
                "p_key": prop_key_state or {"state": "not_present"},
            },
        },
        "shots": [
            {
                "duration_ms": 4000,
                "segments": [{"end_ms": 4000, "motion": "两人在前厅交谈。"}],
                "beat_refs": [1],
                "visual": {
                    "prompt": "前厅内角色甲与角色乙对话。",
                    "scene": "前厅",
                    "location": "前厅",
                    "main_subject": "角色甲",
                    "time_of_day": "day",
                },
                "frames": {
                    "first": {
                        "framing": {"space_id": "hall", "coverage": "full"},
                        "visual_note": "角色甲手持令牌站立，角色乙在门边。",
                        "events": [],
                    },
                    "last": {
                        "framing": {"space_id": "hall", "coverage": "full"},
                        "visual_note": "角色甲点头，角色乙听着。",
                        "events": [],
                    },
                },
            }
        ],
    }


def _patch_gates(manifest: dict, binding_problems: list | None = None):
    return (
        patch("step01_v2.handoff.verify_step01_commit_manifest", return_value=manifest),
        patch("step01_v2.handoff.require_semantic_gate", return_value=None),
        patch("step01_v2.handoff.prior_handoff_binding_problems", return_value=binding_problems or []),
    )


def test_v1_to_v2_handoff_extracts_verified_state_and_marks_unknowns(tmp_path):
    manifest = _seed_v1_chapter(tmp_path / "chapter_004")
    p1, p2, p3 = _patch_gates(manifest)
    with p1, p2, p3:
        handoff = build_v1_bound_handoff(tmp_path / "chapter_004")
        assert handoff["schema"] == V1_HANDOFF_SCHEMA
        assert handoff["source_binding"]["source_version"] == "v1"
        assert handoff["source_binding"]["script_revision"] == "rev_v1_ch04_abc"
        assert handoff["characters"]["角色甲"]["alive"] is True
        assert handoff["characters"]["角色甲"]["present_at_tail"] is True
        assert handoff["characters"]["角色丙"]["alive"] is False
        assert handoff["props"]["p_token"] == {"state": "held", "holder_name": "角色甲"}
        assert handoff["props"]["p_key"] == {"state": "not_present", "reason": "lost_in_prior_chapter"}
        assert "actor_region_coordinates" in handoff["unknown_fields"]
        assert "vehicle_locations" in handoff["unknown_fields"]

        rev = verify_next_initial_from_v1(_next_v2_source(), handoff, prior_dir=tmp_path / "chapter_004")
        assert rev == "rev_v1_ch04_abc"


def test_v1_handoff_rejects_native_v2_chapter(tmp_path):
    manifest = _seed_v1_chapter(tmp_path / "chapter_005", chapter_index=5, v2_source_sha="deadbeef")
    p1, p2, p3 = _patch_gates(manifest)
    with p1, p2, p3, pytest.raises(SpatialIrError) as exc_info:
        build_v1_bound_handoff(tmp_path / "chapter_005")
    assert exc_info.value.code == "HANDOFF_USE_NATIVE_V2"


def test_v1_handoff_rejects_tampered_payload_and_wrong_chapter(tmp_path):
    manifest = _seed_v1_chapter(tmp_path / "chapter_004")
    p1, p2, p3 = _patch_gates(manifest)
    with p1, p2, p3:
        handoff = build_v1_bound_handoff(tmp_path / "chapter_004")
        tampered = deepcopy(handoff)
        tampered["characters"]["角色丙"]["alive"] = True
        with pytest.raises(SpatialIrError) as exc_info:
            verify_next_initial_from_v1(_next_v2_source(), tampered, prior_dir=tmp_path / "chapter_004")
        assert exc_info.value.code == "STALE_OR_TAMPERED_HANDOFF"

        with pytest.raises(SpatialIrError) as exc_info2:
            verify_next_initial_from_v1(_next_v2_source(chapter_index=6), handoff, prior_dir=tmp_path / "chapter_004")
        assert exc_info2.value.code == "HANDOFF_IDENTITY_MISMATCH"


def test_v1_handoff_rejects_deceased_present_and_prop_violations(tmp_path):
    manifest = _seed_v1_chapter(tmp_path / "chapter_004")
    p1, p2, p3 = _patch_gates(manifest)
    with p1, p2, p3:
        handoff = build_v1_bound_handoff(tmp_path / "chapter_004")

        with pytest.raises(SpatialIrError) as exc_dead:
            verify_next_initial_from_v1(
                _next_v2_source(actor_c_absent=False), handoff, prior_dir=tmp_path / "chapter_004"
            )
        assert exc_dead.value.code == "HANDOFF_STATE_MISMATCH"

        with pytest.raises(SpatialIrError) as exc_lost:
            verify_next_initial_from_v1(
                _next_v2_source(prop_key_state={"state": "held", "actor_id": "a"}),
                handoff,
                prior_dir=tmp_path / "chapter_004",
            )
        assert exc_lost.value.code == "HANDOFF_STATE_MISMATCH"

        with pytest.raises(SpatialIrError) as exc_holder:
            verify_next_initial_from_v1(
                _next_v2_source(prop_token_state={"state": "held", "actor_id": "b"}),
                handoff,
                prior_dir=tmp_path / "chapter_004",
            )
        assert exc_holder.value.code == "HANDOFF_STATE_MISMATCH"

        with pytest.raises(SpatialIrError) as exc_absent:
            verify_next_initial_from_v1(
                _next_v2_source(actor_a_absent=True), handoff, prior_dir=tmp_path / "chapter_004"
            )
        assert exc_absent.value.code == "HANDOFF_STATE_MISMATCH"

        # With explicit time jump, living tail character and held prop may transition,
        # while deceased character in present timeline is still rejected.
        rev = verify_next_initial_from_v1(
            _next_v2_source(
                actor_a_absent=True,
                prop_token_state={"state": "placed", "location": {"space_id": "hall", "region_id": "center"}},
            ),
            handoff,
            prior_dir=tmp_path / "chapter_004",
            allow_time_jump=True,
        )
        assert rev == "rev_v1_ch04_abc"


def test_v1_handoff_fails_closed_on_conflicting_prop_records(tmp_path):
    manifest = _seed_v1_chapter(
        tmp_path / "chapter_004",
        lost_props=["p_token"],
    )
    p1, p2, p3 = _patch_gates(manifest)
    with p1, p2, p3, pytest.raises(SpatialIrError) as exc_info:
        build_v1_bound_handoff(tmp_path / "chapter_004")
    assert exc_info.value.code == "HANDOFF_PROJECTION_MISMATCH"


def test_v1_handoff_accepts_omitted_book_index_from_verified_adoption_scope(tmp_path):
    ch_dir = tmp_path / "chapter_004"
    manifest = _seed_v1_chapter(ch_dir)
    script_path = ch_dir / "script_result.json"
    script = json.loads(script_path.read_text(encoding="utf-8"))
    script.pop("book_index", None)
    new_sha = _write_json(script_path, script)
    receipt_path = ch_dir / "step01_adoption.json"
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    receipt["formal_sha256"]["script_result.json"] = new_sha
    _write_json(receipt_path, receipt)

    p1, p2, p3 = _patch_gates(manifest)
    with p1, p2, p3:
        handoff = build_v1_bound_handoff(ch_dir, expected_chapter=4)
        assert handoff["source_binding"]["book_index"] == 1
        assert handoff["source_binding"]["chapter_index"] == 4

