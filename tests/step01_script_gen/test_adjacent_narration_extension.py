"""Independent exact adjacent evidence may augment, never replace, previous narration."""
from copy import deepcopy

import pytest

from step01_script_gen import plan_voice_route as route
from step01_script_gen import plan_voice_revision as pvr


A = "旧宅的家业原本十分普通。"
B = "后来家业逐渐兴旺起来。"


def case(reverse=False):
    novel = A + B
    menu = {"@1": (0, len(A)), "@2": (len(A), len(novel))}
    req = {"id": "R1", "statement": "起初普通而后兴旺", "delivery": "narration", "speaker": "",
           "source_id": "@2" if reverse else "@1", "anchor_id": ""}
    sibling = {"id": "R2", "statement": "无关义务", "delivery": "visual", "speaker": "", "source_id": "@1", "anchor_id": ""}
    data = {"characters": [], "fatal_victims": [], "events": [{"id": "E1", "kind": "main", "summary": "家业"}],
            "facts": [{"id": "F1", "event_id": "E1", "claim": "家业变化", "source_ids": ["@1", "@2"],
                       "requirements": [req, sibling]}]}
    msg = route._SemanticFindingMessage("缺失结论", source_excerpt=A if reverse else B,
         fact_id="F1", requirement_id="R1", dimension="requirement_to_carrier")
    return data, novel, menu, [("anchor_omits_key_conclusion", "R1", msg)]


@pytest.mark.parametrize("reverse", [False, True])
def test_adjacent_exact_sources_preserve_old_audio_and_parent_claim(reverse):
    data, novel, menu, issues = case(reverse)
    before = deepcopy(data)
    result = route.deterministic_adjacent_narration_extensions(data, issues, novel=novel, menu=menu, cap=15,
                                           budget=680, evaluate_candidate=lambda c: [])
    assert data == before and not result["remaining_issues"]
    pieces = result["stage1"]["facts"][0]["requirements"]
    assert [q["statement"] for q in pieces[:2]] == [A, B]
    assert [q["source_id"] for q in pieces[:2]] == ["@1", "@2"]
    old = next(q for q in pieces if q["id"] == "R1")
    assert old["source_id"] == before["facts"][0]["requirements"][0]["source_id"]
    assert pieces[-1] == before["facts"][0]["requirements"][-1]
    assert set(result["review_ids"]) == {"R1", "R1.s1"}
    binding = result["lineage"][0]["source_bound_extension"]
    assert binding["original_requirement"] == before["facts"][0]["requirements"][0]
    assert binding["semantic_approval"] is False and result["applied"][0]["semantic_approval"] is False
    diffs = pvr.build_revision_diff_evidence(data, result["stage1"], menu=menu, novel=novel, lineage=result["lineage"])
    assert any(d.get("kind") == "lineage_transition" and d.get("source_bound_extension") == binding for d in diffs)
    again = route.deterministic_adjacent_narration_extensions(result["stage1"], issues, novel=novel, menu=menu,
                                              cap=15,budget=680,evaluate_candidate=lambda c: [])
    assert again["stage1"] is None and not again["applied"]


@pytest.mark.parametrize("case_id", ["gap", "overlap", "ambiguous", "foreign", "visual", "spoken", "speaker", "quote", "single_ref", "wrong_fact", "fabricated", "nonliteral", "other_dimension", "duplicate_child"])
def test_multispan_does_not_approve_unproven_or_wrong_carriers(case_id):
    data, novel, menu, issues = case()
    req = data["facts"][0]["requirements"][0]
    if case_id == "gap":
        novel = A + "另有事件。" + B; menu["@2"] = (len(A)+5, len(novel))
    elif case_id == "overlap": menu["@2"] = (len(A)-1, len(novel))
    elif case_id == "ambiguous": novel += B
    elif case_id == "foreign": data["facts"][0]["source_ids"] = ["@1"]
    elif case_id in ("visual", "spoken"): req["delivery"] = case_id
    elif case_id == "speaker": req["speaker"] = "甲"
    elif case_id == "quote":
        novel = A + "“" + B + "”"; menu["@2"] = (len(A), len(novel))
    elif case_id == "single_ref":
        menu["@3"] = (0, len(novel)); data["facts"][0]["source_ids"].append("@3")
    elif case_id == "wrong_fact": issues[0][2].fact_id = "F2"
    elif case_id == "fabricated": issues = [("anchor_omits_key_conclusion", "R1", route._StructuredIssueMessage("not independent", requirement_id="R1", fact_id="F1", source_excerpt=B, dimension="requirement_to_carrier"))]
    elif case_id == "nonliteral": issues[0][2].source_excerpt = "然后家业繁荣起来"
    elif case_id == "other_dimension": issues[0][2].dimension = "source_to_fact"
    elif case_id == "duplicate_child": data["facts"][0]["requirements"][1]["id"] = "R1.s1"
    before = deepcopy(data)
    result = route.deterministic_adjacent_narration_extensions(data, issues, novel=novel, menu=menu,
                                       cap=15,budget=680,evaluate_candidate=lambda c: [])
    assert data == before and result["stage1"] is None and result["remaining_issues"] == issues


def test_mechanical_reject_rolls_back_both_children():
    data, novel, menu, issues = case()
    before = deepcopy(data)
    result = route.deterministic_adjacent_narration_extensions(data, issues, novel=novel, menu=menu,
                         cap=15,budget=680,evaluate_candidate=lambda c: [{"code": "voice_budget_over"}])
    assert data == before and result["stage1"] is None and result["remaining_issues"] == issues
    assert result["rejected"][0]["problem_codes"] == ["voice_budget_over"]


def test_combined_dispatch_retains_mandatory_review_and_remaining_findings(monkeypatch):
    data, novel, menu, issues = case()
    other = ("anchor_omits_key_conclusion", "R2", route._SemanticFindingMessage("visual", fact_id="F1", requirement_id="R2", source_excerpt=B, dimension="requirement_to_carrier"))
    original = [*issues, other]
    monkeypatch.setattr(route, "deterministic_finding_extensions", lambda *a, **k: {
        "stage1": None, "applied": [], "rejected": [], "resolved_indexes": [], "remaining_issues": original})
    r = route.deterministic_finding_repairs(data, original, None, novel=novel, menu=menu, cap=15,
                                           budget=680,evaluate_candidate=lambda c: [])
    assert r["remaining_issues"] == [other] and r["resolved_indexes"] == [0]
    assert r["review_ids"] and r["lineage"][0]["source_bound_extension"]["semantic_approval"] is False


@pytest.mark.parametrize("reverse", [False, True])
def test_exact_spoken_pair_preserves_literal_parent_and_speaker(reverse):
    data, _, _, _ = case(reverse)
    novel = "甲道：“" + A + B + "”"
    lo = len("甲道：“")
    menu = {"@1": (lo, lo + len(A)), "@2": (lo + len(A), len(novel) - 1)}
    req = data["facts"][0]["requirements"][0]
    req.update(statement=A + B, delivery="spoken", speaker="甲")
    msg = route._SemanticFindingMessage("缺失一个分句", source_excerpt=A+B, fact_id="F1",
                                        requirement_id="R1", dimension="requirement_to_carrier")
    issues = [("anchor_omits_key_conclusion", "R1", msg)]
    before = deepcopy(data)
    result = route.deterministic_adjacent_narration_extensions(
        data, issues, novel=novel, menu=menu, cap=15, budget=680,
        exact_spoken=True, evaluate_candidate=lambda c: [])
    assert data == before and not result["remaining_issues"]
    pieces = result["stage1"]["facts"][0]["requirements"][:2]
    assert "".join(q["statement"] for q in pieces) == A+B
    assert all(q["speaker"] == "甲" and q["delivery"] == "spoken" for q in pieces)
    assert result["applied"][0]["code"] == "deterministic_exact_adjacent_spoken_split"
    assert result["lineage"][0]["source_bound_extension"]["semantic_approval"] is False
    assert set(result["review_ids"]) == {"R1", "R1.s1"}


@pytest.mark.parametrize("variant", ["different_quote", "gap", "nonliteral", "other_voice", "no_speaker", "wrong_excerpt", "whole_ref", "budget"])
def test_exact_spoken_split_fails_closed(variant):
    data, _, _, _ = case()
    novel = "甲道：“" + A + B + "”"
    lo = len("甲道：“")
    menu = {"@1": (lo, lo + len(A)), "@2": (lo + len(A), len(novel) - 1)}
    req = data["facts"][0]["requirements"][0]
    req.update(statement=A+B, delivery="spoken", speaker="甲")
    msg = route._SemanticFindingMessage("缺失一个分句", source_excerpt=A+B, fact_id="F1",
                                        requirement_id="R1", dimension="requirement_to_carrier")
    if variant == "different_quote":
        novel = "甲道：“" + A + "”“" + B + "”"
        menu["@2"] = (lo + len(A) + 2, len(novel)-1)
    elif variant == "gap":
        novel = "甲道：“" + A + "别的。" + B + "”"
        menu["@2"] = (lo+len(A)+3,len(novel)-1)
    elif variant == "nonliteral":
        req["statement"] = "原文概括"
    elif variant == "other_voice":
        data["facts"][0]["requirements"][1].update(delivery="spoken", speaker="甲", source_id="@2")
    elif variant == "no_speaker":
        req["speaker"] = ""
    elif variant == "wrong_excerpt":
        msg.source_excerpt = B
    elif variant == "whole_ref":
        menu["@3"] = (lo, len(novel)-1)
        data["facts"][0]["source_ids"].append("@3")
    issues = [("anchor_omits_key_conclusion", "R1", msg)]
    before = deepcopy(data)
    result = route.deterministic_adjacent_narration_extensions(
        data, issues, novel=novel, menu=menu, cap=15, budget=680, exact_spoken=True,
        evaluate_candidate=lambda c: [{"code": "voice_budget_over"}] if variant == "budget" else [])
    assert data == before and result["stage1"] is None and result["remaining_issues"] == issues

def _fatal_mount_case(monkeypatch):
    from types import SimpleNamespace
    from step01_script_gen.plan_voice_compiler import Span
    monkeypatch.setenv("STEP01_PLANB_CONTINUOUS_NARRATION", "1")
    monkeypatch.setenv("STEP01_ROUTE_A_PLANB_CROSS_SHOT", "1")
    visual = "村民抬出死者遗体。"
    narration = "众人先前并不知道事情经过，见此情景才明白原来发生了什么。"
    novel = visual+narration
    left, right = Span(0,len(visual)), Span(len(visual),len(novel))
    menu = {"@1": (left.start,left.end), "@2": (right.start,right.end)}
    unit = SimpleNamespace(sequence=1,event_id="E1",delivery="narration",speaker="",
                           span=right,text=narration,cross_shot_kind="continuous_narration",
                           cross_shot_spans=((0,12),(12,len(narration))),fact_uids=("F1",),
                           requirement_ids=("R2",))
    fact = SimpleNamespace(uid="F1",event_id="E1",sources=(Span(0,len(novel)),),
                           requirements=[SimpleNamespace(uid="R1",anchor=left,delivery="visual"),
                                         SimpleNamespace(uid="R2",anchor=right,delivery="narration")])
    prep = SimpleNamespace(lock=SimpleNamespace(units=[unit],facts=[fact]),projected={"fatal_victims":[
        {"name":"死者","event_id":"E1","evidence_id":"@1","flashback_evidence_id":""}]})
    beat = {"event_id":"E1","source_id":"@1","voice_id":"V1","visual_ids":["R1"],
            "fatal_victims":["死者"],"text":visual,"purpose":"死亡确认"}
    return {"shot_beats":[beat]}, prep, menu, novel


def test_fatal_visual_adjacent_narration_source_roundtrip(monkeypatch):
    raw, prep, menu, novel = _fatal_mount_case(monkeypatch)
    before = deepcopy(raw)
    result, resolved, notes = route.stage2_co_source_menu(raw,prep,menu,novel,normalize=True)
    ref = f"@ctx:0:{len(novel)}"
    assert raw == before and len(notes) == 1
    assert result["shot_beats"][0] == {**raw["shot_beats"][0],"source_id":ref}
    assert resolved[ref] == (0,len(novel))
    assert route.stage2_co_source_menu(result,prep,menu,novel) == (result,resolved,[])
    assert route.stage2_co_source_menu(result,prep,menu,novel,normalize=True) == (result,resolved,[])
    assert prep.projected["fatal_victims"][0]["evidence_id"] == "@1"


@pytest.mark.parametrize("variant", ["death_in_voice","wrong_event","unknown_victim","gap","occupied","forged","wrong_old_ref","no_parent","flashback"])
def test_fatal_narration_source_rejects_unproven_death_or_scope(monkeypatch, variant):
    from types import SimpleNamespace
    from step01_script_gen.plan_voice_compiler import Span
    raw, prep, menu, novel = _fatal_mount_case(monkeypatch)
    beat=raw["shot_beats"][0]
    death=prep.projected["fatal_victims"][0]
    if variant == "death_in_voice":
        death["evidence_id"]="@2"
    elif variant == "wrong_event":
        death["event_id"]="E2"
    elif variant == "unknown_victim":
        beat["fatal_victims"]=["他人"]
    elif variant == "gap":
        prep.lock.units[0].span=Span(menu["@2"][0]+1,menu["@2"][1])
        prep.lock.units[0].text=novel[menu["@2"][0]+1:]
    elif variant == "occupied":
        prep.lock.facts[0].requirements.append(SimpleNamespace(uid="R3",anchor=Span(0,1),delivery="visual"))
    elif variant == "forged":
        beat["source_id"]="@ctx:0:1"
    elif variant == "wrong_old_ref":
        beat["source_id"]="@2"
    elif variant == "no_parent":
        prep.lock.facts[0].sources=(Span(*menu["@1"]),Span(*menu["@2"]))
    else:
        death["flashback_evidence_id"]="@1"
    assert route.stage2_co_source_menu(raw,prep,menu,novel,normalize=True) == (raw,menu,[])
