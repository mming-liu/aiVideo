"""Exact, authorized visual split partitions cannot retain copied broad statements."""
from copy import deepcopy

import pytest

from step01_script_gen import plan_voice_revision as pvr


PARTS = ["甲将窗扇推开", "乙提起木桶", "丙点亮灯盏"]
NOVEL = "，".join(PARTS)


def req(rid, text, ref, *, delivery="visual", speaker="", anchor=""):
    return {"id": rid, "statement": text, "delivery": delivery, "speaker": speaker,
            "source_id": ref, "anchor_id": anchor}


def case():
    menu = {f"@1.{i}": (NOVEL.index(part), NOVEL.index(part) + len(part))
            for i, part in enumerate(PARTS, 1)}
    base = req("R1", NOVEL + "。", "@1.3")
    children = [req("R1", NOVEL + "。", "@1.3"),
                req("R1.s1", "，".join(PARTS[:2]) + "。", "@1.1"),
                req("R1.s2", PARTS[1] + "。", "@1.2")]
    return menu, base, children


def test_exact_visual_group_narrows_and_reorders_only_authorized_children():
    menu, base, children = case()
    sibling = req("R2", "旁人站立", "@9")
    original = {"F1": {"requirements": [sibling, base]}}
    candidate = {"F1": {"requirements": [deepcopy(sibling), *children]}}
    lineage = [{"op": "split", "fact_id": "F1", "from_ids": ["R1"],
                "to_ids": ["R1", "R1.s1", "R1.s2"]}]
    norms = []
    pvr._apply_exact_visual_split_normalization(lineage, original, candidate, menu, NOVEL, norms)
    output = candidate["F1"]["requirements"]
    assert output[0] == sibling and [q["id"] for q in output[1:]] == ["R1.s1", "R1.s2", "R1"]
    assert [q["statement"].rstrip("。") for q in output[1:]] == PARTS
    assert [q["source_id"] for q in output[1:]] == ["@1.1", "@1.2", "@1.3"]
    assert len(norms) == 3 and base["statement"] == NOVEL + "。"
    snapshot = deepcopy(candidate)
    pvr._apply_exact_visual_split_normalization(lineage, original, candidate, menu, NOVEL, norms)
    assert candidate == snapshot and len(norms) == 3


@pytest.mark.parametrize("damage", ["lexical_gap", "overlap", "duplicate", "paraphrase", "outside_parent", "nonvisual",
                                    "speaker", "anchor", "ambiguous_parent", "incomplete_group"])
def test_unsafe_or_ambiguous_groups_are_never_normalized(damage):
    menu, base, children = case()
    novel = NOVEL
    if damage == "lexical_gap":
        i, j = menu["@1.2"]; menu["@1.2"] = (i+1, j)
    elif damage == "overlap":
        i, j = menu["@1.1"]; menu["@1.1"] = (i, menu["@1.2"][1])
    elif damage == "duplicate":
        children[2]["source_id"] = "@1.1"
    elif damage == "paraphrase":
        children[1]["statement"] = "有人移动东西"
    elif damage == "outside_parent":
        novel = NOVEL + "，另有人出现"; menu["@1.2"] = (len(NOVEL)+1, len(novel))
    elif damage == "nonvisual":
        children[1]["delivery"] = "narration"
    elif damage == "speaker":
        children[1]["speaker"] = "甲"
    elif damage == "anchor":
        children[1]["anchor_id"] = "@1.2"
    elif damage == "ambiguous_parent":
        novel = NOVEL + "。" + NOVEL + "。"; base["statement"] = NOVEL + "。"
    elif damage == "incomplete_group":
        children.pop()
    original = deepcopy(children)
    assert pvr._normalize_exact_visual_split_group(base, children, menu, novel) is None
    assert children == original


def test_noncontiguous_group_does_not_reorder_sibling():
    menu, base, children = case()
    sibling = req("R2", "其他事实", "@9")
    original = {"F1": {"requirements": [base, sibling]}}
    candidate = {"F1": {"requirements": [children[0], sibling, *children[1:]]}}
    before = deepcopy(candidate)
    norms = []
    pvr._apply_exact_visual_split_normalization([{"op": "split", "fact_id": "F1", "from_ids": ["R1"],
         "to_ids": ["R1", "R1.s1", "R1.s2"]}], original, candidate, menu, NOVEL, norms)
    assert candidate == before and not norms


def test_native_patch_application_keeps_semantic_reverification():
    menu, base, children = case()
    original = {"characters": ["甲", "乙", "丙"], "fatal_victims": [],
                "events": [{"id": "E1", "kind": "main", "summary": "三人行动"}],
                "facts": [{"id": "F1", "event_id": "E1", "claim": "三人动作", "source_ids": list(menu),
                           "requirements": [base]}]}
    fact = deepcopy(original["facts"][0]); fact["requirements"] = children
    patch = {"replace_facts": [fact], "replace_voice_picks": [], "patch_requirements": [],
             "update_fact_sources": [], "remove_voice_pick_ids": [], "update_characters": [],
             "update_fatal_victims": [], "requirement_transitions": [{"op": "split", "from_ids": ["R1"],
                     "to_ids": ["R1", "R1.s1", "R1.s2"], "reason": "独立动作拆分"}]}
    applied = pvr.apply_local_patch(original, patch, affected_fact_ids=["F1"], protected_fact_ids=[],
                allowed_ops=["resplit_affected_requirements"], target_req_ids=["R1"], menu=menu, novel=NOVEL)
    assert applied["lineage_requires_semantic_reverify"] and applied["requires_semantic_reverify"]
    assert [q["statement"].rstrip("。") for q in applied["stage1"]["facts"][0]["requirements"]] == PARTS


def test_unique_literal_span_never_merges_repeated_occurrences_or_drops_emphatic_punctuation():
    assert pvr._unique_visual_statement_span("甲，甲，甲", "甲，甲") is None
    assert pvr._unique_visual_statement_span("开窗，提桶", "开窗！") is None
    span = pvr._unique_visual_statement_span("开窗，提桶", "开窗。")
    assert (span.start, span.end) == (0, 2)
