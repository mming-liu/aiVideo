# -*- coding: utf-8 -*-
"""候选计划身份迁移协议（S04）：显式声明才迁移；缺省保持原行为；正反例全覆盖（匿名夹具，离线）。

协议：`edit_spec["plan_migration"] = {"source_plan_sha256": ..., "source_plan_id": ...}`。
通过全部校验后，候选的 `plan_id` 改为新计划身份，并弹出旧 `script_revision`。
"""
from __future__ import annotations

import copy

from step01_script_gen.candidate_edit import build_candidate, object_digest
from step01_script_gen.plan_feasibility import plan_identity
from tests.step01_script_gen.test_candidate_commit_chain import _plan, _shot, _source


def _old_script():
    """源脚本：携带旧计划（chapter_outline）与与之一致的 plan_id、旧修订号。"""
    old_plan = _plan()
    source = _source()
    source["chapter_outline"] = copy.deepcopy(old_plan)
    source["plan_id"] = plan_identity(old_plan)
    source["script_revision"] = "OLD-REVISION"
    return old_plan, source


def _new_plan():
    """新计划：节拍与台词都有改动（身份必然不同）。"""
    plan = _plan()
    plan["shot_beats"] = plan["shot_beats"] + ["节拍：丙出现｜载体：旁白2"]
    plan["dialogue_lines"] = plan["dialogue_lines"] + ["丙来了。"]
    return plan


def _spec(plan, source, *, beats=(1, 2), lines=(1,), migration=None, drop_refs=False):
    target = _shot(1, "", [1, 2])
    target["narration_segment"] = "甲说：“走。”乙离开。"
    target["subtitle"] = target["narration_segment"]
    target = dict(target, index=1, duration_sec=10.0, duration=10.0,
                  plan_refs={"beats": list(beats), "lines": list(lines)})
    if drop_refs:
        target.pop("plan_refs")
    spec = {"schema": "candidate_edit.v1", "plan_sha256": object_digest(plan),
            "source_sha256": object_digest(source),
            "shots": [{"edit_id": "merge-2", "reason": "同一空间连续事件",
                       "sources": [{"index": s["index"], "sha256": object_digest(s)}
                                   for s in source["shots"]],
                       "target": target}]}
    if migration is not None:
        spec["plan_migration"] = migration
    return spec


def _valid_migration(old_plan):
    return {"source_plan_sha256": object_digest(old_plan), "source_plan_id": plan_identity(old_plan)}


def test_without_declaration_behaviour_is_unchanged():
    """正例：缺省声明 ⇒ 保持原行为（plan_id 与修订号沿用源脚本，不改写）。"""
    old_plan, source = _old_script()
    new_plan = _new_plan()
    candidate, problems = build_candidate(new_plan, source, _spec(new_plan, source))
    assert problems == []
    assert candidate["plan_id"] == source["plan_id"]
    assert candidate["script_revision"] == "OLD-REVISION"


def test_valid_migration_rebinds_plan_id_and_drops_old_revision():
    """正例：声明与校验全部通过 ⇒ plan_id 为新计划身份，旧修订号被清除。"""
    old_plan, source = _old_script()
    new_plan = _new_plan()
    spec = _spec(new_plan, source, migration=_valid_migration(old_plan))
    candidate, problems = build_candidate(new_plan, source, spec)
    assert problems == []
    assert candidate["plan_id"] == plan_identity(new_plan)
    assert candidate["plan_id"] != source["plan_id"]
    assert "script_revision" not in candidate


def test_source_plan_id_mismatch_is_rejected():
    old_plan, source = _old_script()
    source["plan_id"] = "deadbeefdead"
    new_plan = _new_plan()
    spec = _spec(new_plan, source, migration=_valid_migration(old_plan))
    candidate, problems = build_candidate(new_plan, source, spec)
    assert candidate == {}
    assert problems[0]["code"] == "plan_migration_source_id_mismatch"


def test_wrong_source_plan_digest_is_rejected():
    old_plan, source = _old_script()
    new_plan = _new_plan()
    migration = _valid_migration(old_plan)
    migration["source_plan_sha256"] = "0" * 64
    candidate, problems = build_candidate(new_plan, source, _spec(new_plan, source, migration=migration))
    assert candidate == {}
    assert problems[0]["code"] == "plan_migration_source_digest_mismatch"


def test_source_plan_identity_not_matching_its_own_plan_is_rejected():
    """声明的摘要与旧计划一致，但旧计划身份与 plan_id 不符：源脚本已失真，拒绝。"""
    old_plan, source = _old_script()
    source["plan_id"] = "abcdefabcdef"
    migration = {"source_plan_sha256": object_digest(old_plan), "source_plan_id": "abcdefabcdef"}
    new_plan = _new_plan()
    candidate, problems = build_candidate(new_plan, source, _spec(new_plan, source, migration=migration))
    assert candidate == {}
    assert problems[0]["code"] == "plan_migration_identity_mismatch"


def test_dangling_plan_refs_against_new_plan_are_rejected():
    """反例：新计划只有 3 个节拍，镜头仍引用 B5 ⇒ 悬空，必须拒绝而不是静默放行。"""
    old_plan, source = _old_script()
    new_plan = _new_plan()
    spec = _spec(new_plan, source, beats=(1, 5), migration=_valid_migration(old_plan))
    candidate, problems = build_candidate(new_plan, source, spec)
    assert candidate == {}
    assert any(p["code"] == "plan_refs_out_of_range" for p in problems)


def test_missing_plan_refs_is_rejected_under_migration():
    old_plan, source = _old_script()
    new_plan = _new_plan()
    spec = _spec(new_plan, source, drop_refs=True, migration=_valid_migration(old_plan))
    candidate, problems = build_candidate(new_plan, source, spec)
    assert candidate == {}
    assert problems[0]["code"] == "plan_refs_missing"


def test_non_list_plan_refs_container_returns_structured_error():
    """审计反例：plan_refs.beats 为整数或字符串时必须返回结构化错误，不得抛 TypeError 或逐字符误解析。"""
    old_plan, source = _old_script()
    new_plan = _new_plan()
    for bad_beats in (1, "B1"):
        spec = _spec(new_plan, source, migration=_valid_migration(old_plan))
        spec["shots"][0]["target"]["plan_refs"]["beats"] = bad_beats
        candidate, problems = build_candidate(new_plan, source, spec)
        assert candidate == {}, bad_beats
        assert problems[0]["code"] == "plan_refs_invalid_type", bad_beats


def test_malformed_declaration_is_rejected():
    old_plan, source = _old_script()
    new_plan = _new_plan()
    for bad in ("not-an-object", {"source_plan_sha256": "short", "source_plan_id": "x"},
                {"source_plan_sha256": object_digest(old_plan), "source_plan_id": "  "}):
        candidate, problems = build_candidate(new_plan, source, _spec(new_plan, source, migration=bad))
        assert candidate == {}, bad
        assert problems[0]["code"] == "invalid_plan_migration", bad
