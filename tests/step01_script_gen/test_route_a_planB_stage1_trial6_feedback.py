"""Trial 6 controls: actionable local feedback cannot recommend incomplete anchors."""
from __future__ import annotations

import copy

import pytest

from step01_script_gen import plan_voice_revision as pvr
from step01_script_gen import plan_voice_route as route
from tests.step01_script_gen.test_route_a_planB_stage1_wp2_obligation_fidelity import (
    CAP, _load_fixture, _menu,
)
from tests.step01_script_gen.test_route_a_planB_stage1_p2_s1_s6_closure import (
    _StubSvc, _run_scheduler,
)


@pytest.mark.parametrize("scheduler", ["main", "legacy"])
def test_trial6_wire_omits_incomplete_anchor_assignments(monkeypatch, scheduler):
    monkeypatch.setenv("LIGHTWEIGHT_PLAN_TWO_STAGE", "1")
    monkeypatch.setenv("LIGHTWEIGHT_PLAN_VOICE_LOCK", "1")
    monkeypatch.setenv("STEP01_ROUTE_A_PLANB_CROSS_SHOT", "1")
    monkeypatch.delenv("LIGHTWEIGHT_PLAN_SEMANTIC_REVIEW", raising=False)
    monkeypatch.delenv("EPISODE_SPLIT_ENABLED", raising=False)
    monkeypatch.setattr("step01_script_gen.outline.round_archive_writer", lambda *a, **k: None)
    chapter = _load_fixture()["t5_three_groups"]
    novel, draft = chapter["novel_text"], chapter["stage1_draft"]
    budget = float(chapter["budget_sec"])
    menu = _menu(novel)
    diag = route.diagnose_stage1(draft, novel, menu, CAP, budget)
    problems = [p for p in diag["problems"] if p["code"] == "voice_unrepresentable"]
    assert len(problems) == 3
    before = copy.deepcopy(problems)
    assert all(not c["content_complete"] for p in problems
               for c in p["legal_actions"]["anchor_pair_candidates"])
    assert all("同组可选锚点组合：" in p["reason"] for p in problems)
    assert all("遗漏义务原文的组合不得选择" in pvr._local_problem_reason_for_prompt(p) for p in problems)
    svc = _StubSvc([draft])
    result = _run_scheduler(scheduler, novel, svc, budget_max=budget)
    assert result["executable"] is False
    assert svc.schemas[1] == "voice_lock_local_patch"
    prompt = svc.requests[1].user_prompt
    assert "同组可选锚点组合：" not in prompt
    assert "遗漏义务原文的组合不得选择" in prompt
    assert "每项须全七字段" in prompt
    assert problems == before
    assert svc.live_calls == 0



def test_trial6_nested_rejection_feedback_does_not_repeat_bad_options(monkeypatch):
    monkeypatch.setenv("STEP01_ROUTE_A_PLANB_CROSS_SHOT", "1")
    chapter = _load_fixture()["t5_three_groups"]
    novel = chapter["novel_text"]
    diag = route.diagnose_stage1(chapter["stage1_draft"], novel, _menu(novel),
                                 CAP, float(chapter["budget_sec"]))
    problem = next(p for p in diag["problems"] if p["code"] == "voice_unrepresentable")
    unresolved = [{"code": problem["code"], "reason": problem["reason"]}]
    evidence = {
        "unresolved_problems": unresolved,
        "rejection_feedback": {
            "unresolved_problems": copy.deepcopy(unresolved),
            "rejection_code": "local_revision_new_blocker",
            "attribution": {"newly_introduced": [{"code": "voice_missing_anchor", "reason": "R5 anchor missing"}]},
        },
    }
    before = copy.deepcopy(evidence)
    projected = pvr._local_problem_evidence_for_prompt(evidence)
    assert "unresolved_problems" not in projected
    assert "同组可选锚点组合：" not in projected["rejection_feedback"]["unresolved_problems"][0]["reason"]
    assert projected["rejection_feedback"]["attribution"]["newly_introduced"][0]["reason"] == "R5 anchor missing"
    assert evidence == before



def _sibling_fixture(monkeypatch):
    from step01_script_gen import lightweight_plan_two_stage as lpt
    monkeypatch.setenv("LIGHTWEIGHT_PLAN_TWO_STAGE", "1")
    monkeypatch.setenv("LIGHTWEIGHT_PLAN_VOICE_LOCK", "1")
    monkeypatch.setenv("STEP01_ROUTE_A_PLANB_CROSS_SHOT", "1")
    monkeypatch.setenv("LIGHTWEIGHT_PLAN_SEMANTIC_REVIEW", "1")
    monkeypatch.delenv("EPISODE_SPLIT_ENABLED", raising=False)
    monkeypatch.setattr("step01_script_gen.outline.round_archive_writer", lambda *a, **k: None)
    novel = (
        "天色已晚，院中堆着许多待搬的木箱，甲穿着厚重外衣低头仔细检查着每个木箱上的封条，"
        "乙站在门口将两扇沉重的大门一并合上，院墙外忽然响起一阵脚步声。甲说道：“先不要出门。”"
    )
    _, menu = lpt._source_menu(novel, CAP)
    draft = {
        "characters": ["甲", "乙"], "fatal_victims": [],
        "events": [{"id": "E1", "kind": "main", "summary": "检查并关门"}],
        "facts": [
            {"id": "F1", "event_id": "E1", "claim": "甲核查封条，乙关闭院门", "source_ids": ["@1.1", "@1.2"],
             "requirements": [
                 {"id": "R1", "statement": "甲核查木箱封条", "delivery": "narration",
                  "speaker": "", "source_id": "@1.1", "anchor_id": ""},
                 {"id": "R2", "statement": "乙关闭院门", "delivery": "narration",
                  "speaker": "", "source_id": "@1.2", "anchor_id": ""},
             ]},
            {"id": "F2", "event_id": "E1", "claim": "暂不出门", "source_ids": ["@2", "@3"],
             "requirements": [{"id": "R3", "statement": "先不要出门。", "delivery": "spoken",
                               "speaker": "甲", "source_id": "@3", "anchor_id": "@3"}]},
        ],
    }
    return novel, menu, draft


def test_trial6_provisional_proposals_are_separate_from_strict_solver(monkeypatch):
    novel, menu, draft = _sibling_fixture(monkeypatch)
    problems = route.diagnose_stage1(draft, novel, menu, CAP, 100)["problems"]
    assert any(p["code"] == "voice_unrepresentable" for p in problems)
    targets = pvr.target_req_ids_for_problems(problems, draft)
    args = dict(target_req_ids=targets, provisional_req_ids=route.initial_provisional_narration_ids(draft))
    strict = route.repair_selection_options(draft, problems, menu, novel, CAP, 100, target_req_ids=targets)
    original = copy.deepcopy(draft)
    proposals = route.provisional_selection_proposals(
        draft, problems, menu, novel, CAP, 100, **args, semantic_review_enabled=True, strict_options=strict,
    )
    witness = next(p for p in proposals if p["requirement_id"] == "R1")
    assert witness["proposed_source_id"] == "@1.2"
    assert witness["content_complete"] is False and witness["requires_semantic_review"] is True
    assert witness["fixed_sibling_id"] == "R2"
    assert draft == original
    assert route.repair_selection_options(draft, problems, menu, novel, CAP, 100, target_req_ids=targets) == strict
    assert route.provisional_selection_proposals(
        draft, problems, menu, novel, CAP, 100, **args, semantic_review_enabled=False, strict_options=strict,
    ) == []
    explicit = copy.deepcopy(draft)
    explicit["facts"][0]["requirements"][0]["anchor_id"] = "@1.1"
    fixed = route.provisional_selection_proposals(
        explicit, problems, menu, novel, CAP, 100, **args, semantic_review_enabled=True, strict_options=strict,
    )
    assert not any(p["requirement_id"] == "R1" for p in fixed)


@pytest.mark.parametrize("scheduler", ["main", "legacy"])
@pytest.mark.parametrize("approve", [True, False])
def test_trial6_provisional_reselect_requires_proof_through_actual_scheduler(monkeypatch, scheduler, approve):
    from tests.step01_script_gen.test_route_a_planB_stage1_contract_fix import _empty_patch, _req_item, _review_payload
    from tests.step01_script_gen.test_route_a_v2_five_run_batch3_feedback_and_e2e import _build_stage2_with_visuals_and_fatal

    novel, menu, draft = _sibling_fixture(monkeypatch)
    patch = _empty_patch(patch_requirements=[_req_item(draft, "R1", source_id="@1.2", anchor_id="@1.2")])
    candidate = copy.deepcopy(draft)
    candidate["facts"][0]["requirements"][0].update(source_id="@1.2", anchor_id="@1.2")
    assert route.provisional_reselect_review_ids(draft, candidate) == {"R1"}
    prepared = route.prepare(candidate, novel, menu, CAP, 100)
    stage2 = _build_stage2_with_visuals_and_fatal(prepared, menu)
    packets = []

    def reviewer(packet):
        packets.append(copy.deepcopy(packet))
        assert packet["provisional_reselect_review_ids"] == ["R1"]
        assert "R1" in packet["narration_checks"]
        answer = _review_payload(packet)
        if not approve:
            answer["narration_proofs"] = [proof for proof in answer["narration_proofs"]
                                          if proof["requirement_id"] != "R1"]
        return answer

    svc = _StubSvc([draft, patch, stage2])
    result = _run_scheduler(scheduler, novel, svc, budget_max=100, semantic_reviewer=reviewer)
    assert "未批准暂选来源提议" in svc.requests[1].user_prompt
    assert packets
    assert bool(result["executable"]) is approve
    if approve:
        assert "voice_lock_beats" in svc.schemas
    else:
        assert "voice_lock_beats" not in svc.schemas


def test_trial6_forced_proof_survives_no_omitted_context_and_retry(monkeypatch):
    from tests.step01_script_gen.test_route_a_planB_stage1_contract_fix import _review_payload
    novel, menu, data = _sibling_fixture(monkeypatch)
    data["facts"][0]["requirements"][0].update(source_id="@1.2", anchor_id="@1.2",
                                               statement=novel[menu["@1.2"][0]:menu["@1.2"][1]])
    prepared = route.prepare(data, novel, menu, CAP, 100)
    assert "R1" not in route._narration_checks(prepared, novel)
    packet = route.semantic_review_packet(prepared, novel, required_review_ids={"R1"})
    assert "R1" in packet["narration_checks"]
    payload = _review_payload(packet)
    payload["narration_proofs"] = [p for p in payload["narration_proofs"] if p["requirement_id"] != "R1"]
    out = route.evaluate_semantic_review_payload(payload, prepared, novel_text=novel, required_review_ids={"R1"})
    assert not out["is_legal_empty"]
    retry = route.evaluate_semantic_review_retry_payload(
        payload, prepared, novel_text=novel, retained_findings=[], required_review_ids={"R1"},
    )
    assert not retry["is_legal_empty"]



def test_semantic_findings_restore_only_unique_omitted_paragraph_separators(monkeypatch):
    novel, menu, data = _sibling_fixture(monkeypatch)
    data["facts"][0]["requirements"][0].update(source_id="@1.2", anchor_id="@1.2",
                                               statement=novel[menu["@1.2"][0]:menu["@1.2"][1]])
    extra = "掌柜先核对契据。\n\n    第二天才交割货款。"
    novel += "\n\n" + extra
    prepared = route.prepare(data, novel, menu, CAP, 100)
    raw = {"dimension": "source_to_fact", "code": "fact_omits_key_plot", "fact_id": "",
           "requirement_id": "", "source_excerpt": "掌柜先核对契据。第二天才交割货款。",
           "reason": "遗漏交割时序", "suggestion": "补齐原文责任"}
    payload = {"findings": [raw]}
    before = copy.deepcopy(payload)
    outcome = route.evaluate_semantic_review_payload(payload, prepared, novel_text=novel)
    assert not outcome["protocol_errors"] and not outcome["is_legal_empty"]
    assert outcome["issues"][0][2].source_excerpt == extra and payload == before
    assert outcome["normalizations"][0]["code"] == "semantic_finding_paragraph_whitespace_restored"
    for bad, source in ((raw["source_excerpt"].replace("。", "！", 1), novel),
                        (raw["source_excerpt"], novel + "\n\n" + extra),
                        (raw["source_excerpt"], novel.replace(extra, extra.replace("\n\n    ", " ")))):
        out = route.evaluate_semantic_review_payload({"findings": [dict(raw, source_excerpt=bad)]},
                                                     prepared, novel_text=source)
        assert out["protocol_errors"] and not out["issues"] and not out["is_legal_empty"]


@pytest.mark.parametrize("scheduler", ["main", "legacy"])
def test_trial7_skeleton_then_selection_preserves_semantic_structure(monkeypatch, scheduler):
    from tests.step01_script_gen.test_route_a_planB_stage1_contract_fix import _review_payload
    from tests.step01_script_gen.test_route_a_v2_five_run_batch3_feedback_and_e2e import _build_stage2_with_visuals_and_fatal

    novel, menu, skeleton = _sibling_fixture(monkeypatch)
    monkeypatch.setenv("STEP01_PLANB_CARRIER_SKELETON", "1")
    skeleton["facts"][0]["requirements"].append({
        "id": "R4", "statement": "甲穿厚重外衣", "delivery": "visual",
        "speaker": "", "source_id": "@1.2", "anchor_id": "",
    })
    catalog = route.skeleton_selection_catalog(skeleton, menu, novel, CAP)
    assert {r["requirement_id"] for r in catalog} == {"R1", "R2", "R3"}
    selection = {"selections": [
        {"requirement_id": "R1", "source_id": "@1.2", "anchor_id": ""},
        {"requirement_id": "R2", "source_id": "@1.2", "anchor_id": ""},
        {"requirement_id": "R3", "source_id": "@3", "anchor_id": "@3"},
    ]}
    candidate = route.apply_skeleton_source_selection(skeleton, selection, catalog, menu)
    assert candidate["facts"][0]["requirements"][3-1] == skeleton["facts"][0]["requirements"][3-1]
    for old_fact, new_fact in zip(skeleton["facts"], candidate["facts"], strict=True):
        assert {k: v for k, v in old_fact.items() if k != "requirements"} == {
            k: v for k, v in new_fact.items() if k != "requirements"}
        for old_req, new_req in zip(old_fact["requirements"], new_fact["requirements"], strict=True):
            assert {k: v for k, v in old_req.items() if k not in ("source_id", "anchor_id")} == {
                k: v for k, v in new_req.items() if k not in ("source_id", "anchor_id")}
    prepared = route.prepare(candidate, novel, menu, CAP, 100)
    stage2 = _build_stage2_with_visuals_and_fatal(prepared, menu)
    packets = []

    def reviewer(packet):
        packets.append(copy.deepcopy(packet))
        return _review_payload(packet)

    svc = _StubSvc([skeleton, selection, stage2])
    result = _run_scheduler(scheduler, novel, svc, budget_max=100, semantic_reviewer=reviewer)
    assert result["executable"], result.get("failure")
    assert svc.schemas == ["voice_lock_carrier_skeleton", "voice_lock_source_selection", "voice_lock_beats"]
    assert packets and packets[0]["provisional_reselect_review_ids"] == ["R1"]
    assert "R1" in packets[0]["narration_checks"]


def test_trial7_selection_rejects_unauthorized_semantic_edits_and_missing_ids(monkeypatch):
    novel, menu, skeleton = _sibling_fixture(monkeypatch)
    catalog = route.skeleton_selection_catalog(skeleton, menu, novel, CAP)
    good = {"selections": [
        {"requirement_id": "R1", "source_id": "@1.2", "anchor_id": ""},
        {"requirement_id": "R2", "source_id": "@1.2", "anchor_id": ""},
        {"requirement_id": "R3", "source_id": "@3", "anchor_id": "@3"},
    ]}
    for mutation in (
        {"selections": good["selections"][:-1]},
        {"selections": good["selections"] + good["selections"][:1]},
        {"selections": [{"requirement_id": "R1", "source_id": "@1.2", "anchor_id": "", "delivery": "visual"},
                        *good["selections"][1:]]},
        {"selections": [{"requirement_id": "R1", "source_id": "@3", "anchor_id": ""},
                        *good["selections"][1:]]},
    ):
        with pytest.raises(route.VoiceCompileError):
            route.apply_skeleton_source_selection(skeleton, mutation, catalog, menu)



def test_trial8_skeleton_prompt_has_nested_schema_example_and_rejects_flattened_reply(monkeypatch):
    import json
    novel, menu, skeleton = _sibling_fixture(monkeypatch)
    example = json.loads(route.CARRIER_SKELETON_PROMPT.rsplit("：\n", 1)[-1])
    assert set(example) == {"characters", "events", "fatal_victims", "facts"}
    assert isinstance(example["facts"][0]["requirements"][0], dict)
    assert "不逐句建事实" in route.CARRIER_SKELETON_PROMPT
    assert "实际可播表达能完整承载" in route.CARRIER_SKELETON_PROMPT
    assert "程序形式候选不是语义批准" in route.SOURCE_SELECTION_PROMPT
    assert "真实引语与作者说明按原文归因分别承载" in route.CARRIER_SKELETON_PROMPT
    flattened = copy.deepcopy(skeleton)
    flattened["obligations"] = [q for fact in flattened["facts"] for q in fact["requirements"]]
    for fact in flattened["facts"]:
        fact["requirements"] = [q["delivery"] for q in fact["requirements"]]
    with pytest.raises(route.VoiceCompileError):
        route.skeleton_selection_catalog(flattened, menu, novel, CAP)



def test_trial9_skeleton_roster_closes_only_declared_names(monkeypatch):
    novel, menu, draft = _sibling_fixture(monkeypatch)
    draft["characters"] = ["乙"]
    before = copy.deepcopy(draft)
    catalog = route.skeleton_selection_catalog(draft, menu, novel, CAP)
    assert len(catalog) == 3
    normalized, records = route.skeleton_declared_roster(draft)
    assert normalized["characters"] == ["乙", "甲"]
    assert normalized["facts"] == draft["facts"] and draft == before
    assert records == [{"code": "skeleton_declared_roster_added", "speaker": "甲", "requirement_ids": ["R3"]}]
    invalid = copy.deepcopy(draft)
    invalid["facts"][1]["requirements"][0]["speaker"] = ""
    with pytest.raises(route.VoiceCompileError):
        route.skeleton_selection_catalog(invalid, menu, novel, CAP)



@pytest.mark.parametrize("scheduler", ["main", "legacy"])
def test_trial10_one_prelock_skeleton_correction_retains_outer_envelope(monkeypatch, scheduler):
    from tests.step01_script_gen.test_route_a_planB_stage1_contract_fix import _review_payload
    from tests.step01_script_gen.test_route_a_v2_five_run_batch3_feedback_and_e2e import _build_stage2_with_visuals_and_fatal
    novel, menu, skeleton = _sibling_fixture(monkeypatch)
    monkeypatch.setenv("STEP01_PLANB_CARRIER_SKELETON", "1")
    malformed = copy.deepcopy(skeleton)
    malformed["facts"][1]["requirements"][0]["speaker"] = ""
    selection = {"selections": [
        {"requirement_id": "R1", "source_id": "@1.2", "anchor_id": ""},
        {"requirement_id": "R2", "source_id": "@1.2", "anchor_id": ""},
        {"requirement_id": "R3", "source_id": "@3", "anchor_id": "@3"},
    ]}
    c = route.skeleton_selection_catalog(skeleton, menu, novel, CAP)
    prepared = route.prepare(route.apply_skeleton_source_selection(skeleton, selection, c, menu), novel, menu, CAP, 100)
    stage2 = _build_stage2_with_visuals_and_fatal(prepared, menu)
    svc = _StubSvc([malformed, skeleton, selection, stage2])
    result = _run_scheduler(scheduler, novel, svc, budget_max=100, semantic_reviewer=_review_payload)
    assert result["executable"], result.get("failure")
    assert svc.schemas == ["voice_lock_carrier_skeleton", "voice_lock_carrier_skeleton",
                           "voice_lock_source_selection", "voice_lock_beats"]
    assert "R3.delivery/speaker" in svc.requests[1].user_prompt
    assert result["revision"]["stage_calls"]["stage1"] == 3



def test_trial11_prelock_source_closure_only_uses_exact_declared_refs(monkeypatch):
    novel, menu, skeleton = _sibling_fixture(monkeypatch)
    skeleton["facts"][0]["source_ids"] = ["@1.1"]
    before = copy.deepcopy(skeleton)
    with pytest.raises(route.VoiceCompileError):
        route.skeleton_selection_catalog(skeleton, menu, novel, CAP)
    closed, notes = route.skeleton_close_declared_evidence(skeleton, menu)
    assert closed["facts"][0]["source_ids"] == ["@1.1", "@1.2"]
    assert closed["facts"][0]["requirements"] == before["facts"][0]["requirements"]
    assert skeleton == before
    assert notes == [{"code": "skeleton_declared_fact_source_added", "fact_id": "F1",
                      "requirement_id": "R2", "source_id": "@1.2"}]
    assert route.skeleton_selection_catalog(closed, menu, novel, CAP)
    invalid = copy.deepcopy(skeleton)
    invalid["facts"][0]["requirements"][1]["source_id"] = "@999"
    with pytest.raises(route.VoiceCompileError):
        route.skeleton_close_declared_evidence(invalid, menu)



@pytest.mark.parametrize("scheduler", ["main", "legacy"])
def test_trial12_mixed_quote_prelock_refinement_preserves_lineage(monkeypatch, scheduler):
    from tests.step01_script_gen.test_route_a_planB_stage1_contract_fix import _review_payload
    from tests.step01_script_gen.test_route_a_v2_five_run_batch3_feedback_and_e2e import _build_stage2_with_visuals_and_fatal
    novel, menu, original = _sibling_fixture(monkeypatch)
    monkeypatch.setenv("STEP01_PLANB_CARRIER_SKELETON", "1")
    original["facts"][1]["requirements"][0]["statement"] = "甲说道：“先不要出门。”"
    cat = route.skeleton_selection_catalog(original, menu, novel, CAP)
    risks = route.skeleton_refinement_risks(original, cat, novel, menu, CAP)
    assert any(x["requirement_id"] == "R3" and "quote_statement_contains_outside_context" in x["reasons"] for x in risks)
    refined = copy.deepcopy(original)
    refined["facts"][1]["requirements"][0]["statement"] = "先不要出门。"
    refined["facts"][1]["requirements"].append({
        "id": "R3.s1", "statement": "甲开口说话", "delivery": "visual",
        "speaker": "", "source_id": "@2", "anchor_id": "",
    })
    lineage = route.validate_skeleton_refinement(original, refined, risks)
    assert lineage[0]["from_ids"] == ["R3"] and lineage[0]["to_ids"] == ["R3", "R3.s1"]
    tampered = copy.deepcopy(refined)
    tampered["facts"][0]["requirements"][0]["statement"] = "未授权改变"
    with pytest.raises(route.VoiceCompileError):
        route.validate_skeleton_refinement(original, tampered, risks)
    selection = {"selections": [
        {"requirement_id": "R1", "source_id": "@1.2", "anchor_id": ""},
        {"requirement_id": "R2", "source_id": "@1.2", "anchor_id": ""},
        {"requirement_id": "R3", "source_id": "@3", "anchor_id": "@3"},
    ]}
    newcat = route.skeleton_selection_catalog(refined, menu, novel, CAP)
    candidate = route.apply_skeleton_source_selection(refined, selection, newcat, menu)
    prep = route.prepare(candidate, novel, menu, CAP, 100)
    stage2 = _build_stage2_with_visuals_and_fatal(prep, menu)
    packets = []

    def reviewer(packet):
        packets.append(copy.deepcopy(packet))
        return _review_payload(packet)

    correction = {"replacements": [{"requirement_id": "R3", "parts": refined["facts"][1]["requirements"]}],
                  "kept_requirement_ids": [r["requirement_id"] for r in risks if r["requirement_id"] != "R3"]}
    svc = _StubSvc([original, correction, selection, stage2])
    marker = "旧轮独立核验的关键条件不可遗漏"
    result = _run_scheduler(scheduler, novel, svc, budget_max=100, semantic_reviewer=reviewer,
                            replan_feedback=[{"code": "actual_prior_review", "detail": marker}])
    for request in svc.requests[:3]:
        assert marker in request.user_prompt
    assert result["executable"], result.get("failure")
    assert svc.schemas == ["voice_lock_carrier_skeleton", "voice_lock_carrier_refinement",
                           "voice_lock_source_selection", "voice_lock_beats"]
    assert "quote_statement_contains_outside_context" in svc.requests[1].user_prompt
    assert result["revision"]["carrier_refinement_lineage"] == lineage
    assert packets and any(x["kind"] == "lineage_transition" for x in packets[0]["revision_diffs"])



def test_trial12_whole_quote_needs_three_legal_segments(monkeypatch):
    monkeypatch.setenv("STEP01_ROUTE_A_PLANB_CROSS_SHOT", "1")
    parts = [
        "甲必须先把昨日出入仓库的所有记录逐项核验清楚，不能随意猜测其中任何一处。".replace("甲", "你"),
        "即使暂时没有发现问题，也要保留全部凭据，待明天逐项交给掌柜核对。",
        "倘若发现账册对不上实物，就留在原地等候，不得私自离开或销毁证据。",
    ]
    novel = "甲说道：“" + "".join(parts) + "”"
    pos = novel.index("“") + 1
    menu = {}
    for i, part in enumerate(parts, 1):
        menu[f"@{i}"] = (pos, pos+len(part))
        pos += len(part)
    fact = {"id": "F1", "event_id": "E1", "source_ids": list(menu)}
    req = {"id": "R1", "statement": "".join(parts), "delivery": "spoken", "speaker": "甲"}
    row = {"evidence_id": "@1"}
    witness = route._skeleton_quote_extent_witness(req, fact, row, menu, novel, CAP)
    assert witness["status"] == "whole_source_multi"
    assert witness["refs"] == ["@1", "@2", "@3"]
    short_fact = {**fact, "source_ids": ["@1", "@2"]}
    missing = route._skeleton_quote_extent_witness(req, short_fact, row, menu, novel, CAP)
    assert missing["status"] == "partial_source_only"
    assert missing["refs"] == []




def test_trial13_mandatory_refinement_cannot_keep_or_copy_long_unrepresentable(monkeypatch):
    novel, menu, original = _sibling_fixture(monkeypatch)
    req = original["facts"][0]["requirements"][0]
    original["facts"][0]["source_ids"].append("@1")
    req.update(statement=novel[menu["@1"][0]:menu["@1"][1]], source_id="@1")
    catalog = route.skeleton_selection_catalog(original, menu, novel, CAP)
    risks = route.skeleton_refinement_risks(original, catalog, novel, menu, CAP)
    mandatory = route.mandatory_skeleton_risk_ids(risks)
    assert "R1" in mandatory
    with pytest.raises(route.VoiceCompileError):
        route.apply_carrier_refinement(original, {"replacements": [], "kept_requirement_ids": [x["requirement_id"] for x in risks]},
                                       risks, menu, novel, CAP)
    with pytest.raises(route.VoiceCompileError):
        route.apply_carrier_refinement(original, {"replacements": [{"requirement_id": "R1", "parts": [req]}],
                                       "kept_requirement_ids": [x["requirement_id"] for x in risks if x["requirement_id"] != "R1"]},
                                       risks, menu, novel, CAP)


def test_trial14_all_facts_semantic_targets_still_protect_unrelated_requirements(monkeypatch):
    from step01_script_gen import lightweight_plan_two_stage as lpt
    from tests.step01_script_gen.test_route_a_planB_stage1_contract_fix import _empty_patch, _req_item
    novel, menu, draft = _sibling_fixture(monkeypatch)
    # Both facts touched, but R2 is a readonly sibling of R1.
    problems = lpt._tag_problem_owners(lpt._enrich_problems([
        lpt._problem("anchor_omits_key_conclusion", "R1", "前提需补全"),
        lpt._problem("anchor_omits_key_conclusion", "R3", "结论需补全"),
    ], draft, menu=menu, novel=novel, cap=CAP), stage1=True)
    assert not pvr.can_use_local_revision(draft, problems)
    narrow = pvr.targeted_allfact_semantic_scope(draft, problems)
    assert narrow and set(narrow["target_req_ids"]) == {"R1", "R3"}
    assert narrow["scope"]["protected_req_ids"] == ["R2"]
    assert set(narrow["target_permissions"]) == {"R1", "R3"}
    scope = narrow["scope"]

    def apply(patch):
        return pvr.apply_local_patch(
            draft, patch, affected_fact_ids=scope["affected_fact_ids"],
            protected_fact_ids=scope["protected_fact_ids"], protected_req_ids=scope["protected_req_ids"],
            allowed_ops=narrow["allowed_ops"], target_req_ids=narrow["target_req_ids"],
            target_permissions=narrow["target_permissions"], fact_permissions=narrow["fact_permissions"],
            menu=menu, novel=novel,
        )

    good = _empty_patch(patch_requirements=[_req_item(draft, "R1", source_id="@1.2", anchor_id="@1.2")])
    actual = apply(good)["stage1"]
    assert actual["facts"][0]["requirements"][1] == draft["facts"][0]["requirements"][1]
    bad = _empty_patch(patch_requirements=[_req_item(draft, "R2", source_id="@1.1", anchor_id="@1.1")])
    with pytest.raises(pvr.LocalRevisionError):
        apply(bad)



def test_trial14_semantic_output_footer_lists_program_required_ids(monkeypatch):
    monkeypatch.setenv("STEP01_ROUTE_A_PLANB_CROSS_SHOT", "1")
    monkeypatch.setenv("STEP01_PLANB_CARRIER_SKELETON", "1")
    packet = {"narration_checks": {"R2": [], "R1": []}, "spoken_checks": {"R8": []}}
    footer = route.semantic_review_output_footer(packet)
    assert "旁白必核ID：R1、R2" in footer and "台词/内心必核ID：R8" in footer
    assert "findings、narration_proofs、spoken_proofs" in footer
    monkeypatch.delenv("STEP01_PLANB_CARRIER_SKELETON")
    assert route.semantic_review_output_footer(packet) == ""

def test_trial15_joint_candidate_witness_does_not_approve_semantics(monkeypatch):
    novel, menu, draft = _sibling_fixture(monkeypatch)
    cat = route.skeleton_selection_catalog(draft, menu, novel, CAP)
    joint = route.skeleton_joint_selection_catalog(draft, cat, menu, novel, CAP, 100)
    assert joint["chapter_within_voice_budget"]
    assert set(joint["chapter_mechanical_assignment"]) == {"R1", "R2", "R3"}
    assert joint["chapter_mechanical_assignment"]["R1"] == joint["chapter_mechanical_assignment"]["R2"]
    assert not joint["semantic_approval"]
    assert joint["scope"] == "current_candidate_pools_only"


def test_trial15_joint_conflict_with_individually_legal_exact_sources(monkeypatch):
    novel, menu, draft = _sibling_fixture(monkeypatch)
    reqs = draft["facts"][0]["requirements"]
    for req, ref in zip(reqs, ("@1.1", "@1.2"), strict=True):
        req["statement"] = novel[slice(*menu[ref])]
        req["source_id"] = ref
    cat = route.skeleton_selection_catalog(draft, menu, novel, CAP)
    assert all(row["candidates"] for row in cat)
    joint = route.skeleton_joint_selection_catalog(draft, cat, menu, novel, CAP, 100)
    assert not joint["chapter_mechanical_assignment"]
    assert any(c["status"] == "no_assignment_in_pool" and c["requirement_ids"] == ["R1", "R2"]
               for c in joint["components"])
    risks = route.skeleton_refinement_risks(draft, cat, novel, menu, CAP)
    joint_ids = {r["requirement_id"] for r in risks if "joint_candidate_pool_infeasible" in r["reasons"]}
    assert joint_ids == {"R1", "R2"}
    # Keeping the entire proved-infeasible component is not a correction.
    with pytest.raises(route.VoiceCompileError, match="joint_pool"):
        route.apply_carrier_refinement(draft, {"replacements": [],
                                     "kept_requirement_ids": [r["requirement_id"] for r in risks]},
                                       risks, menu, novel, CAP)
    # One visual proposal can resolve the mechanical component; it remains
    # subject to independent semantic review rather than being auto-approved.
    edit = {**reqs[1], "delivery": "visual"}
    fixed, fixed_cat, _, _ = route.apply_carrier_refinement(
        draft, {"replacements": [{"requirement_id": "R2", "parts": [edit]}],
                "kept_requirement_ids": [r["requirement_id"] for r in risks if r["requirement_id"] != "R2"]},
        risks, menu, novel, CAP,
    )
    assert fixed["facts"][0]["requirements"][0] == reqs[0]
    assert route.skeleton_joint_selection_catalog(fixed, fixed_cat, menu, novel, CAP)["chapter_mechanical_assignment"]


def test_trial15_unique_exact_statement_outside_provisional_evidence(monkeypatch):
    novel, menu, draft = _sibling_fixture(monkeypatch)
    req = draft["facts"][0]["requirements"][0]
    req.update(statement=novel[slice(*menu["@1.2"])], source_id="@1.1")
    cat = route.skeleton_selection_catalog(draft, menu, novel, CAP)
    row = next(r for r in cat if r["requirement_id"] == "R1")
    assert row["exact_evidence_verified"] and row["exact_outside_provisional"]
    assert [r for r, _ in row["candidates"]] == ["@1.2"]


def test_trial16_pre_skeleton_playability_keeps_unassigned_semantics(monkeypatch):
    novel, menu, _ = _sibling_fixture(monkeypatch)
    frozen = copy.deepcopy(menu)
    report = route.skeleton_source_playability(novel, menu, CAP)
    group = next(x for x in report if x["source"] == "@1")
    assert group["full_coverage_status"] == "no_full_coverage_in_menu"
    assert ["@1.1", "@1.2"] in group["forbidden_pairs"]
    assert all(w["unassigned_text"] and not w["whole_source_covered"] for w in group["witnesses"])
    assert all(not x["semantic_approval"] for x in report)
    assert menu == frozen


def test_trial16_continuous_legal_sentence_boundaries_are_not_rejected(monkeypatch):
    monkeypatch.setenv("STEP01_ROUTE_A_PLANB_CROSS_SHOT", "1")
    a = "甲必须先把昨日出入仓库的所有记录逐项核验清楚，不能随意猜测其中任何一处。"
    b = "即使暂时没有发现问题，也要保留全部凭据，待明天逐项交给掌柜核对。"
    novel = a + b
    menu = {"@1": (0, len(novel)), "@1.1": (0, len(a)), "@1.2": (len(a), len(novel))}
    group = route.skeleton_source_playability(novel, menu, CAP)[0]
    assert group["full_coverage_status"] == "mechanical_witness"
    assert group["witnesses"][0]["whole_source_covered"]
    assert not group["forbidden_pairs"]
    assert not group["semantic_approval"]
    quoted = "甲说道：“" + novel + "”"
    offset = quoted.index("“") + 1
    quoted_menu = {ref: (start + offset, end + offset) for ref, (start, end) in menu.items()}
    quote_group = route.skeleton_source_playability(quoted, quoted_menu, CAP)[0]
    assert quote_group["mechanics"] == "spoken"
    assert quote_group["full_coverage_status"] == "mechanical_witness"


def test_trial19_empty_narration_explicitly_materializes_real_selected_voice(monkeypatch):
    novel, menu, draft = _sibling_fixture(monkeypatch)
    req = draft["facts"][0]["requirements"][0]
    draft["facts"][0]["source_ids"].append("@1")
    req.update(statement=novel[slice(*menu["@1"])], source_id="@1")
    frozen = copy.deepcopy(draft)
    cat = route.skeleton_selection_catalog(draft, menu, novel, CAP)
    risks = route.skeleton_refinement_risks(draft, cat, novel, menu, CAP)
    proposal = {**req, "statement": "", "source_id": "@1.1"}
    fixed, fixed_cat, normalizations, lineage = route.apply_carrier_refinement(
        draft, {"replacements": [{"requirement_id": "R1", "parts": [proposal]}],
                "kept_requirement_ids": [r["requirement_id"] for r in risks if r["requirement_id"] != "R1"]},
        risks, menu, novel, CAP,
    )
    assert draft == frozen
    assert fixed["facts"][0]["requirements"][0]["statement"] == novel[slice(*menu["@1.1"])]
    assert any(n["code"] == "carrier_refinement_exact_voice_materialized" for n in normalizations)
    assert route.skeleton_joint_selection_catalog(fixed, fixed_cat, menu, novel, CAP)["chapter_mechanical_assignment"]
    diffs = pvr.build_revision_diff_evidence(frozen, fixed, menu=menu, novel=novel, lineage=lineage)
    assert any(d.get("requirement_id") == "R1" and "statement" in d.get("before", {}) for d in diffs)
    # Selecting a long, infeasible source with an empty statement does not
    # bypass the normal voice feasibility authority.
    bad = {**proposal, "source_id": "@1"}
    with pytest.raises(route.VoiceCompileError):
        route.apply_carrier_refinement(
            draft, {"replacements": [{"requirement_id": "R1", "parts": [bad]}],
                    "kept_requirement_ids": [r["requirement_id"] for r in risks if r["requirement_id"] != "R1"]},
            risks, menu, novel, CAP,
        )


def test_trial20_single_voice_relocation_preserves_all_beat_bindings():
    from types import SimpleNamespace

    lock = SimpleNamespace(units=[SimpleNamespace(sequence=n) for n in (1, 2, 3)])
    prepared = SimpleNamespace(lock=lock)
    menu = {"@1": (0, 4), "@2": (8, 12), "@3": (16, 20), "@4": (24, 28), "@5": (32, 36)}
    def beat(ref, voice, visual):
        return {"source_id": ref, "voice_id": voice, "event_id": "E1",
                "visual_ids": visual, "fatal_victims": [], "text": ref, "purpose": ref}
    data = {"shot_beats": [beat("@1", "V1", []), beat("@4", "V3", ["R4"]),
                           beat("@2", "", ["R2"]), beat("@3", "V2", ["R3"]),
                           beat("@5", "", ["R5"])], "end_hook": "unchanged"}
    original = copy.deepcopy(data)
    new, note = route.propose_single_voice_order_repair(data, prepared, menu)
    assert data == original and new["end_hook"] == original["end_hook"]
    assert new["shot_beats"] == [original["shot_beats"][i] for i in (0, 2, 3, 1, 4)]
    assert note["voice_id"] == "V3" and note["from_index"] == 1 and note["to_index"] == 3
    for change in ("fatal", "event", "overlap", "duplicate"):
        bad, bad_menu = copy.deepcopy(data), dict(menu)
        if change == "fatal":
            bad["shot_beats"][2]["fatal_victims"] = ["角色"]
        elif change == "event":
            bad["shot_beats"][2]["event_id"] = "E2"
        elif change == "overlap":
            bad_menu["@3"] = (16, 26)
        else:
            bad["shot_beats"][2]["voice_id"] = "V2"
        assert route.propose_single_voice_order_repair(bad, prepared, bad_menu) is None


def test_trial21_director_preflight_collects_frozen_mount_conflicts_without_rewriting():
    from step01_v2.chapter import voice_carrier_binding_issues

    voices = {"N8": {"beats": [9]}, "D1": {"beats": [7]}}
    source = {"shots": [
        {"beat_refs": [7], "speech": [{"voice_ref": "D1"}]},
        {"beat_refs": [10], "speech": [{"voice_ref": "N8"}, {"voice_ref": "D1"}]},
        {"beat_refs": [11], "speech": [{"voice_ref": "UNKNOWN"}]},
    ]}
    frozen = copy.deepcopy(source)
    issues = voice_carrier_binding_issues(source, voices)
    assert [r["path"] for r in issues] == ["shots[1].speech[0].voice_ref", "shots[1].speech[1].voice_ref"]
    assert "合法冻结 beat_refs=[9]" in issues[0]["message"]
    assert "全稿尚未挂载对应节拍=[9]" in issues[0]["message"]
    assert source == frozen
    source["shots"][1]["beat_refs"] = [9, 10]
    assert [r["path"] for r in voice_carrier_binding_issues(source, voices)] == ["shots[1].speech[1].voice_ref"]


def test_trial21_director_prompt_reverse_mount_table_identifies_silent_beat():
    import json
    from step01_v2.production import build_author_user_prompt

    bundle = {"plan_sha256": "frozen", "beats": ["first", "visual", "third"], "required_facts": [],
              "voice_index": [{"id": "D1", "beats": [1], "speaker_name": "角色", "delivery": "spoken"},
                              {"id": "N1", "beats": [3], "speaker_name": "", "delivery": "narration"}]}
    prompt = build_author_user_prompt(identity={"book_name": "测试", "book_index": 1, "chapter_index": 1},
                                      novel_text="原文", plan_bundle=bundle)
    payload = json.loads(prompt[prompt.index("{"):prompt.index("\n\n# 本章小说原文")])
    assert payload["frozen_beat_voice_mounts"] == [
        {"beat_ref": 1, "voice_refs": ["D1"]}, {"beat_ref": 2, "voice_refs": []},
        {"beat_ref": 3, "voice_refs": ["N1"]},
    ]
    assert "相同故事时间线" in payload["frozen_voice_mount_rule"]


def test_worn_prop_follows_actor_without_hand_hold_or_false_loss():
    from step01_v2.author_skeleton import _held_prop_overload_issues
    from step01_v2.chapter import compile_chapter
    from step01_v2.compiler import SpatialIrError
    from shared.frame_world_projection import build_step02a_spatial_context, owned_world_appearance
    from step01_script_gen.constraints.world_state import replay_world_state
    from tests.step01_v2.test_chapter import _director2

    ir, plan = _director2()
    ir["props"].extend([{"id": "accessory", "label": "佩戴饰物"}, {"id": "pass", "label": "手持票据"}])
    ir["initial"]["props"].update(accessory={"state": "worn", "actor_id": "staff"},
                                   **{"pass": {"state": "held", "actor_id": "staff"}})
    assert not _held_prop_overload_issues(ir["initial"], "initial")
    over = copy.deepcopy(ir["initial"])
    over["props"]["third"] = {"state": "held", "actor_id": "staff"}
    assert _held_prop_overload_issues(over, "initial")
    ir["shots"][1]["frames"]["last"]["events"].append({
        "op": "set_prop", "prop_id": "accessory", "to": {"state": "not_present"},
        "basis": "饰物滑落，已不在佩戴者身上",
    })
    script = compile_chapter(ir, plan)
    rep = replay_world_state(script)
    assert not rep["findings"], rep["findings"]
    start = rep["shots"]["1"]["ff"]["props"]["accessory"]
    moved = rep["shots"]["2"]["ff"]["props"]["accessory"]
    detached = rep["shots"]["3"]["lf"]["props"]["accessory"]
    assert start["state"] == moved["state"] == "worn"
    assert start["worn_by"] == moved["worn_by"] == "值班员甲"
    assert start["space_id"] == "hall" and moved["space_id"] == "station"
    assert not start["holder"] and not moved["holder"]
    assert detached["state"] == "not_present" and detached["former_worn_by"] == "值班员甲"
    # Same data is consumed by frame prompts; do not call a downstream model.
    spatial = build_step02a_spatial_context(script)
    world = spatial["world_state_shots"]["3"]["lf"]["props"]
    static, _, overrides = owned_world_appearance("整洁衣领，佩戴饰物", "", {"值班员甲"}, world)
    assert static == "整洁衣领"
    assert "不得重新佩戴已脱离的佩戴饰物" in overrides
    assert owned_world_appearance("佩戴饰物", "", {"访客乙"}, world)[0] == "佩戴饰物"
    wrong = copy.deepcopy(ir)
    wrong["initial"]["props"]["accessory"]["actor_id"] = "unregistered"
    with pytest.raises(SpatialIrError):
        compile_chapter(wrong, plan)
    forged = copy.deepcopy(ir)
    forged["shots"][1]["frames"]["last"]["events"][-1]["to"]["former_actor_id"] = "guest"
    with pytest.raises(SpatialIrError):
        compile_chapter(forged, plan)


def test_prop_worn_g1_requires_exact_owner_and_independent_verify():
    from step01_script_gen.director_closure import normalize_director_closure
    from step01_script_gen.orchestrator.repair_accept import _director_g1_closure
    from tests.step01_script_gen.test_director_g1_placement import _fixture

    before, candidate, issue = _fixture()
    issue.closure_condition = {"version": 1, "kind": "prop_worn",
                               "expected": {"worn_by": "A"}, "watch_frames": ["ff", "lf"]}
    assert normalize_director_closure(issue.closure_condition) == issue.closure_condition
    shot = candidate["shots"][0]
    rows = [shot["frame_prop_states"]["ff"][0], shot["frame_prop_states"]["kfs"][0][0],
            shot["frame_prop_states"]["lf"][0]]
    owner = {"name": "A", "presence": "present", "on_screen": True,
             "support": {"id": "studio", "region_id": "shelf"}}
    shot["frame_layouts"] = {"ff": [owner], "kfs": [[owner]], "lf": [owner]}
    for row in rows:
        row.update(state="worn", worn_by="A")
    assert _director_g1_closure(before, candidate, issue) is None
    assert _director_g1_closure(before, candidate, issue, audit_verified_shots={"1"})
    for key, value in [("worn_by", "B"), ("state", "held"), ("holder", "A"),
                       ("region_id", "other"), ("former_worn_by", "A")]:
        bad = copy.deepcopy(candidate)
        bad["shots"][0]["frame_prop_states"]["kfs"][0][0][key] = value
        assert _director_g1_closure(before, bad, issue, audit_verified_shots={"1"}) is None
    bad = copy.deepcopy(candidate)
    bad["shots"][0]["frame_layouts"]["lf"] = []
    assert _director_g1_closure(before, bad, issue, audit_verified_shots={"1"}) is None


def test_trial23_hard_component_refinement_prioritized_over_unrelated_advisories():
    risks = [
        {"requirement_id": "R1", "reasons": ["partial_source_coverage_not_semantic_proof"]},
        {"requirement_id": "R2", "reasons": ["no_eligible_individual_source"]},
        {"requirement_id": "R3", "reasons": ["shares_source_with_unrealizable_requirement"],
         "related_empty_pool_ids": ["R2"]},
        {"requirement_id": "R4", "reasons": ["joint_candidate_pool_infeasible"],
         "joint_component": {"requirement_ids": ["R4", "R5"]}},
        {"requirement_id": "R5", "reasons": ["joint_candidate_pool_infeasible"],
         "joint_component": {"requirement_ids": ["R4", "R5"]}},
        {"requirement_id": "R6", "reasons": ["visual_statement_quoted_or_audible_context"]},
    ]
    assert [r["requirement_id"] for r in route.prioritized_skeleton_refinement_risks(risks)] == [
        "R2", "R3", "R4", "R5"]
    assert route.prioritized_skeleton_refinement_risks([risks[0], risks[-1]]) == [risks[0], risks[-1]]


def test_trial23_blank_exact_narration_must_not_drop_prior_source_evidence(monkeypatch):
    novel, menu, draft = _sibling_fixture(monkeypatch)
    reqs = draft["facts"][0]["requirements"]
    for req, ref in zip(reqs, ("@1.1", "@1.2"), strict=True):
        req.update(statement=novel[slice(*menu[ref])], source_id=ref)
    cat = route.skeleton_selection_catalog(draft, menu, novel, CAP)
    risks = route.skeleton_refinement_risks(draft, cat, novel, menu, CAP)
    wrong = {**reqs[0], "statement": "", "source_id": "@1.2"}
    with pytest.raises(route.VoiceCompileError, match="exact_source_omission"):
        route.apply_carrier_refinement(
            draft, {"replacements": [{"requirement_id": "R1", "parts": [wrong]}],
                    "kept_requirement_ids": [r["requirement_id"] for r in risks if r["requirement_id"] != "R1"]},
            risks, menu, novel, CAP,
        )


def test_trial24_program_combined_selection_repairs_only_mechanical_witness(monkeypatch):
    novel, menu, skeleton = _sibling_fixture(monkeypatch)
    catalog = route.skeleton_selection_catalog(skeleton, menu, novel, CAP)
    witness, joint = route.skeleton_mechanical_candidate(skeleton, catalog, menu, novel, CAP, 100)
    assert witness and not route.diagnose_stage1(witness, novel, menu, CAP, 100)["problems"]
    assert joint["chapter_within_voice_budget"] and not joint["semantic_approval"]
    bad = route.apply_skeleton_source_selection(
        skeleton, {"selections": [
            {"requirement_id": "R1", "source_id": "@1.1", "anchor_id": "@1.1"},
            {"requirement_id": "R2", "source_id": "@1.2", "anchor_id": "@1.2"},
            {"requirement_id": "R3", "source_id": "@3", "anchor_id": "@3"},
        ]}, catalog, menu,
    )
    assert route.diagnose_stage1(bad, novel, menu, CAP, 100)["problems"]
    repaired, notes = route.repair_skeleton_combined_selection(skeleton, bad, catalog, menu, novel, CAP, 100)
    assert notes and not route.diagnose_stage1(repaired, novel, menu, CAP, 100)["problems"]
    assert all(n["semantic_approval"] is False for n in notes)
    assert repaired["facts"][1] == bad["facts"][1]
    for original, changed in zip(bad["facts"][0]["requirements"], repaired["facts"][0]["requirements"], strict=True):
        assert {k:v for k,v in original.items() if k not in ("source_id","anchor_id")} == {
            k:v for k,v in changed.items() if k not in ("source_id","anchor_id")}
    assert route.source_reselection_review_ids(repaired, {n["requirement_id"] for n in notes}) == {
        n["requirement_id"] for n in notes if n["delivery"] == "narration"}
    assert route.repair_skeleton_combined_selection(skeleton, repaired, catalog, menu, novel, CAP, 100) == (repaired, [])


def test_trial25_single_adjacent_event_merge_mechanical_only_and_explicit_review(monkeypatch):
    monkeypatch.setenv("STEP01_ROUTE_A_PLANB_CROSS_SHOT", "1")
    from step01_script_gen import lightweight_plan_two_stage as lpt

    novel = "甲确是本地掌柜。家铺属于赵家私产。甲平日负责核对账目。甲说道：“账目已经核对。”"
    _, menu = lpt._source_menu(novel, CAP)
    def req(rid, ref):
        return {"id": rid, "statement": novel[slice(*menu[ref])], "delivery": "narration",
                "speaker": "", "source_id": ref, "anchor_id": ref}
    skeleton = {"characters": ["甲"], "fatal_victims": [],
                "events": [{"id": "E1", "summary": "交代甲的工作", "kind": "铺垫"},
                           {"id": "E2", "summary": "交代铺子产权", "kind": "推进"}],
                "facts": [
                    {"id": "F1", "event_id": "E1", "claim": "甲负责铺子账目", "source_ids": ["@1", "@3"],
                     "requirements": [req("R1", "@1"), req("R3", "@3")]},
                    {"id": "F2", "event_id": "E2", "claim": "铺子是赵家私产", "source_ids": ["@2"],
                     "requirements": [req("R2", "@2")]},
                ]}
    quote_ref = next(ref for ref, span in menu.items() if novel[slice(*span)] == "账目已经核对。")
    skeleton["facts"][0]["source_ids"].append(quote_ref)
    skeleton["facts"][0]["requirements"].append({
        **req("R4", quote_ref), "delivery": "spoken", "speaker": "甲",
    })
    original = copy.deepcopy(skeleton)
    catalog = route.skeleton_selection_catalog(skeleton, menu, novel, CAP)
    assert not route.skeleton_mechanical_candidate(skeleton, catalog, menu, novel, CAP, 100)[0]
    merged, notes = route.propose_skeleton_adjacent_event_merge(skeleton, catalog, menu, novel, CAP, 100)
    assert skeleton == original and merged and len(notes) == 1
    assert notes[0]["from_ids"] == ["E1", "E2"] and notes[0]["semantic_approval"] is False
    assert merged["events"][0]["kind"] == "铺垫 / 推进"
    assert merged["facts"][1]["requirements"] == original["facts"][1]["requirements"]
    assert route.skeleton_mechanical_candidate(
        merged, route.skeleton_selection_catalog(merged, menu, novel, CAP), menu, novel, CAP, 100,
    )[0]
    diffs = pvr.build_revision_diff_evidence(skeleton, merged)
    assert any(d["kind"] == "events_modified" for d in diffs)
    assert any(d.get("fact_id") == "F2" and d["before"]["event_id"] == "E2" for d in diffs)
    valid = {"event_merge_proofs": [{"from_event_ids": ["E1", "E2"], "to_event_id": "E1",
                                     "approved": True, "left_excerpt": "甲确是本地掌柜",
                                     "right_excerpt": "家铺属于赵家私产",
                                     "explanation": "同一场景连续交代，前后因果和产权均保留。"}]}
    assert not route._event_merge_review_errors(valid, novel, notes)
    for key, value in (("approved", False), ("right_excerpt", "甲确是本地掌柜"), ("to_event_id", "E2")):
        bad = copy.deepcopy(valid)
        bad["event_merge_proofs"][0][key] = value
        assert route._event_merge_review_errors(bad, novel, notes)
    assert route._event_merge_review_errors({}, novel, notes)
    for boundary in ("背景", "高潮", "回忆"):
        bad = copy.deepcopy(skeleton)
        bad["events"][1]["kind"] = boundary
        assert route.propose_skeleton_adjacent_event_merge(
            bad, route.skeleton_selection_catalog(bad, menu, novel, CAP), menu, novel, CAP, 100,
        ) == (None, [])
    bad = copy.deepcopy(skeleton)
    bad["fatal_victims"] = [{"name": "甲", "event_id": "E2", "evidence_id": "@2", "flashback_evidence_id": ""}]
    assert route.propose_skeleton_adjacent_event_merge(
        bad, route.skeleton_selection_catalog(bad, menu, novel, CAP), menu, novel, CAP, 100,
    ) == (None, [])


def test_event_merge_proof_accepts_exact_union_of_adjacent_owned_sources_only():
    novel = "甲在本处。随后查看账目。乙另赴外地。"
    left_first = novel.index("随后")
    right_start = novel.index("乙")
    check = {"from_ids": ["E1", "E2"], "to_ids": ["E1"],
             "left_source_spans": [[0, left_first], [left_first, right_start]],
             "right_source_spans": [[right_start, len(novel)]]}
    proof = {"event_merge_proofs": [{"from_event_ids": ["E1", "E2"], "to_event_id": "E1",
                                     "approved": True, "left_excerpt": novel[:right_start],
                                     "right_excerpt": novel[right_start:], "explanation": "仅测试逐字来源校验。"}]}
    assert not route._event_merge_review_errors(proof, novel, [check])
    separated = {**check, "left_source_spans": [[0, left_first], [left_first + 1, right_start]]}
    assert route._event_merge_review_errors(proof, novel, [separated])
    invalid = copy.deepcopy(proof)
    invalid["event_merge_proofs"][0]["left_excerpt"] = novel
    assert route._event_merge_review_errors(invalid, novel, [check])


def test_coverage_preferred_joint_witness_respects_budget_and_is_not_semantic(monkeypatch):
    novel, menu, draft = _sibling_fixture(monkeypatch)
    cat = route.skeleton_selection_catalog(draft, menu, novel, CAP)
    report = route.skeleton_joint_selection_catalog(draft, cat, menu, novel, CAP, 100)
    assert report["chapter_preferred_assignment"]
    assert report["chapter_preferred_estimate_sec"] <= 100
    assert report["preferred_ranking"] == "surface_coverage_proxy_not_semantic_approval"
    assert not report["semantic_approval"]
    assert set(report["chapter_preferred_assignment"]) == set(report["chapter_mechanical_assignment"])


def test_g1_prop_action_visual_only_verified_unchanged_ledger_and_all_targets():
    from step01_script_gen.quality_issues import Issue
    from step01_script_gen.orchestrator.repair_accept import _director_g1_closure

    people = [{"name": name, "presence": "present", "on_screen": True,
               "support": {"id": "boat", "region_id": "bow"}} for name in ("持有人甲", "动作乙")]
    props = [{"id": pid, "state": "held", "holder": "持有人甲", "space_id": "boat", "region_id": "bow"}
             for pid in ("rod", "pot")]
    shot = {"index": 1, "director_state_delta": {"status": "unchanged", "changes": []},
            "frame_layouts": {"ff": people, "lf": people, "kfs": [people]},
            "frame_prop_states": {"ff": props, "lf": props, "kfs": [props]},
            "keyframes": [{"t_sec": 2.0, "desc": "动作乙拿壶倒水。"}],
            "ff_desc": "动作乙拿壶倒水。", "lf_desc": "动作乙拿壶倒水。",
            "prompt": "动作乙拿壶倒水。", "motion_desc": "动作乙拿壶倒水。",
            "motion_segments": [{"start": 0.0, "end": 4.0, "text": "动作乙拿壶倒水。"}]}
    before = {"shots": [shot]}
    candidate = copy.deepcopy(before)
    new = candidate["shots"][0]
    for key in ("ff_desc", "lf_desc", "prompt", "motion_desc"):
        new[key] = "动作乙在岸边整理衣袖。"
    new["keyframes"][0]["desc"] = new["motion_segments"][0]["text"] = new["ff_desc"]
    issue = Issue(code="model_audit_PROP_CONTINUITY", severity="visual_risk", message="动作与账本冲突",
                  shot_id="1", entity_id="持有人甲", frame_id="ff", field_path="ff_desc",
                  evidence="动作乙拿壶倒水", closure_condition={
                      "version": 1, "kind": "prop_action_visual_reaudited",
                      "expected": {"action_actor": "动作乙", "holder": "持有人甲", "prop_ids": ["rod", "pot"],
                                   "forbidden_excerpts": ["动作乙拿壶倒水"]}, "watch_frames": ["ff", "lf"]},
                  repair_targets=[{"shot_id": "1", "field_path": k}
                                  for k in ("ff_desc", "lf_desc", "prompt", "motion_desc", "keyframes[0].desc")])
    assert _director_g1_closure(before, candidate, issue) is None
    assert _director_g1_closure(before, candidate, issue, audit_verified_shots={"1"})
    for adjust in ("old_text", "old_segment", "holder", "timing", "wrong_actor", "unsafe_none"):
        bad = copy.deepcopy(candidate)
        bad_issue = copy.deepcopy(issue)
        c = bad["shots"][0]
        if adjust == "old_text":
            c["lf_desc"] = shot["lf_desc"]
        elif adjust == "old_segment":
            c["motion_segments"][0]["text"] = shot["motion_segments"][0]["text"]
        elif adjust == "holder":
            c["frame_prop_states"]["ff"][0]["holder"] = "动作乙"
        elif adjust == "timing":
            c["motion_segments"][0]["end"] = 5.0
        elif adjust == "wrong_actor":
            bad_issue.closure_condition["expected"]["action_actor"] = "其他人"
        else:
            bad_issue.closure_condition = ""
        assert _director_g1_closure(before, bad, bad_issue, audit_verified_shots={"1"}) is None


def test_continuous_narration_contract_is_independent_and_frozen(monkeypatch):
    from step01_script_gen import plan_voice_compiler as compiler
    from step01_script_gen import lightweight_plan as lw
    from step01_script_gen import lightweight_plan_two_stage as lpt
    from step01_script_gen.plan_feasibility_parts.voice_represent import plan_voice_cross_shot_spans
    from tests.step01_script_gen.test_route_a_planB_cross_shot import (
        ANON_QUOTE_24, ANON_MIXED_SPOKEN_QUOTE, _TwoStageSvc, _enable_planb, _menu_ref,
    )

    _enable_planb(monkeypatch)
    monkeypatch.setenv("STEP01_PLANB_CONTINUOUS_NARRATION", "1")
    novel = ANON_QUOTE_24 + "值班员说：“" + ANON_MIXED_SPOKEN_QUOTE + "”"
    table, menu = lpt._source_menu(novel, CAP)
    narr_ref = _menu_ref(novel, menu, ANON_QUOTE_24)
    spoken_ref = _menu_ref(novel, menu, ANON_MIXED_SPOKEN_QUOTE)
    assert "连续旁白跨镜" in table
    stage1 = {"characters": ["值班员"], "events": [{"id": "E1", "summary": "交代核验责任并发出命令", "kind": "推进"}],
              "fatal_victims": [], "facts": [
                  {"id": "F1", "event_id": "E1", "claim": "核验条件和流程以及明确命令",
                   "source_ids": [narr_ref, spoken_ref], "requirements": [
                       {"id": "R1", "statement": ANON_QUOTE_24, "delivery": "narration", "speaker": "",
                        "source_id": narr_ref, "anchor_id": narr_ref},
                       {"id": "R2", "statement": ANON_MIXED_SPOKEN_QUOTE, "delivery": "spoken", "speaker": "值班员",
                        "source_id": spoken_ref, "anchor_id": spoken_ref},
                   ]},
              ]}
    stage2 = {"unsupported_fact_ids": [], "shot_beats": [
        {"event_id": "E1", "text": "交代核验责任与时间顺序", "purpose": "旁白", "source_id": narr_ref,
         "voice_id": "V1", "visual_ids": [], "fatal_victims": []},
        {"event_id": "E1", "text": "值班员开口交代命令", "purpose": "对白", "source_id": spoken_ref,
         "voice_id": "V2", "visual_ids": [], "fatal_victims": []},
    ], "end_hook": "", "hook_voice_ids": []}
    prep = route.prepare(stage1, novel, menu, CAP, 680)
    unit = prep.lock.units[0]
    assert unit.delivery == "narration" and unit.cross_shot_kind == "continuous_narration"
    spans = unit.cross_shot_spans
    assert 2 <= len(spans) <= 4
    assert "".join(unit.text[a:b] for a,b in spans) == unit.text
    assert unit.duration_sec >= sum(float(route._estimate_duration(unit.text[a:b])) for a,b in spans)
    svc = _TwoStageSvc(stage1, stage2)
    result = lw.generate_lightweight_outline_result(novel, service=svc, budget_max=680)
    assert result["executable"], result.get("failure")
    plan = result["plan"]
    assert plan_voice_cross_shot_spans(plan, voice_id="N1", text=unit.text) == spans
    assert lpt._filter_planb_acceptance_problems(
        [{"code": "budget_unrepresentable", "kind": "narration", "path": "narration_lines[0]", "index": 1}], plan, CAP,
    ) == []
    from tests.step01_script_gen.test_route_a_planB_cross_shot import _director_ir
    from step01_v2.chapter import compile_chapter, voice_assignment_issues
    from step01_v2.authoring import authoring_voice_index
    from step01_v2.compiler import SpatialIrError
    from shared import speech_execution as speech

    ir = _director_ir(plan, "值班员", spans, unit.text)
    for shot in ir["shots"]:
        shot["speech"][0].update(voice_ref="N1", speaker_visibility="off_screen",
                                 mouth_visibility="out_of_frame", sync_requirement="none")
    spoken_shot = _director_ir(plan, "值班员", [(0,len(ANON_MIXED_SPOKEN_QUOTE))], ANON_MIXED_SPOKEN_QUOTE)["shots"][0]
    spoken_shot["beat_refs"] = [2]
    ir["shots"].append(spoken_shot)
    compiled = compile_chapter(ir, plan)
    report, problems = speech.gate_problems(compiled, plan=plan)
    assert not problems and report["status"] == speech.STATUS_RESOLVED
    execution = speech.resolve_speech_execution(compiled, plan=plan)
    assert execution["voices"]["N1"]["text"] == unit.text
    assert execution["voices"]["N1"]["spans"] == [list(x) for x in spans] or tuple(map(tuple,execution["voices"]["N1"]["spans"])) == spans
    broken = copy.deepcopy(ir)
    broken["shots"][1]["timeline"] = "another_lane"
    assert any(p["code"] == "SPEECH_TIMELINE_MISMATCH" for p in voice_assignment_issues(
        broken, {v["id"]:v for v in authoring_voice_index(plan)}))
    broken = copy.deepcopy(ir)
    broken["shots"][1]["speech"][0]["text_span"][0] += 1
    with pytest.raises(SpatialIrError):
        compile_chapter(broken, plan)
    bad = copy.deepcopy(plan)
    frozen = next(u for u in bad["voice_contract"]["lock"]["units"] if u["delivery"] == "narration")
    frozen.pop("cross_shot_kind")
    assert plan_voice_cross_shot_spans(bad, voice_id="N1", text=unit.text) is None
    # No narration eligibility for a closed spoken quotation, even with both switches enabled.
    assert compiler.plan_continuous_narration_spans(
        "“" + ANON_QUOTE_24 + "”", compiler.Span(1, len(ANON_QUOTE_24)+1), cap=CAP,
    ) is None
    monkeypatch.delenv("STEP01_PLANB_CONTINUOUS_NARRATION")
    assert plan_voice_cross_shot_spans(plan, voice_id="N1", text=unit.text) is None
    assert compiler.plan_continuous_narration_spans(novel, compiler.Span(*menu[narr_ref]), cap=CAP) is None


def test_trial30_quote_overlap_report_explicit_single_compatible_choice(monkeypatch):
    monkeypatch.setenv("STEP01_ROUTE_A_PLANB_CROSS_SHOT", "1")
    monkeypatch.setenv("STEP01_PLANB_CONTINUOUS_NARRATION", "1")
    a = "清晨，港口值班员逐项核对货船登记编号和封条编号，并核对箱外货单。".replace("。", "，")
    mid = "随后将“核验单”递给主管，"
    b = "主管仔细对照仓库记录，确认各箱编号与登记表完全一致之后保存凭据。"
    novel = a + mid + b
    menu = {"@1": (0, len(novel)), "@1.1": (0, len(a+mid)), "@1.2": (len(a), len(novel))}
    r = route.skeleton_source_playability(novel, menu, CAP)[0]
    assert r["quote_overlap_texts"] == ["核验单"]
    assert r["max_compatible_distinct_refs"] == 1
    assert r["compatible_examples_exhaustive"]
    assert {tuple(x) for x in r["maximal_compatible_examples"]} == {("@1.1",), ("@1.2",)}
    assert r["full_coverage_status"] == "no_full_coverage_in_menu"


def test_trial31_skeleton_budget_lower_bound_targets_narration_without_dialogue_loss(monkeypatch):
    novel, menu, draft = _sibling_fixture(monkeypatch)
    cat = route.skeleton_selection_catalog(draft, menu, novel, CAP)
    joint = route.skeleton_joint_selection_catalog(draft, cat, menu, novel, CAP, 10)
    assert joint["exhaustive_component_min_sec"] > 10
    risks = route.skeleton_refinement_risks(draft, cat, novel, menu, CAP, 10)
    budget_targets = {r["requirement_id"] for r in risks if "chapter_voice_budget_infeasible" in r["reasons"]}
    assert budget_targets == {"R1","R2"}
    assert "R3" not in budget_targets and route.skeleton_refinement_required(risks)
    assert {r["requirement_id"] for r in route.prioritized_skeleton_refinement_risks(risks)} == budget_targets
    payload = {"replacements": [], "kept_requirement_ids": [r["requirement_id"] for r in risks]}
    with pytest.raises(route.VoiceCompileError, match="chapter_voice_budget"):
        route.apply_carrier_refinement(draft, payload, risks, menu, novel, CAP, 10)

def test_trial32_initial_carrier_catalog_does_not_advertise_narration(monkeypatch):
    from step01_script_gen import lightweight_plan_two_stage as lpt
    from tests.step01_script_gen.test_route_a_planB_cross_shot import ANON_QUOTE_24

    monkeypatch.setenv("STEP01_ROUTE_A_PLANB_CROSS_SHOT", "1")
    monkeypatch.setenv("STEP01_PLANB_CONTINUOUS_NARRATION", "1")
    novel = ANON_QUOTE_24
    table, menu = lpt._source_menu(novel, CAP)
    assert "连续旁白跨镜" in table
    projected = lpt._carrier_skeleton_source_table(table)
    assert "连续旁白跨镜" not in projected
    assert novel in projected
    assert lpt._source_menu(novel, CAP) == (table, menu)
    assert lpt._carrier_skeleton_source_table("@1 20.0s连续旁白跨镜 连续旁白跨镜") == "@1 仅来源（载体待核） 连续旁白跨镜"
    assert "680" in lpt._carrier_playability_prompt(novel, menu, CAP, 680)
    monkeypatch.delenv("STEP01_PLANB_CONTINUOUS_NARRATION")
    assert lpt._carrier_skeleton_source_table(table) == table


def test_trial32_refinement_prompt_reports_required_joint_budget_reduction(monkeypatch):
    from step01_script_gen import lightweight_plan_two_stage as lpt

    novel, menu, draft = _sibling_fixture(monkeypatch)
    cat = route.skeleton_selection_catalog(draft, menu, novel, CAP)
    risks = route.skeleton_refinement_risks(draft, cat, novel, menu, CAP, 10)
    risks = route.prioritized_skeleton_refinement_risks(risks)
    prompt = lpt._carrier_refinement_prompt("risk", draft, risks, menu=menu, novel=novel, cap=CAP, budget=10)
    assert "预算必修" in prompt
    assert "不能全部 kept" in prompt
    assert "必要的不可见条件" in prompt

def test_trial33_attached_quote_visual_context_preserves_ref_ids(monkeypatch):
    from step01_script_gen import lightweight_plan_two_stage as lpt
    from step01_script_gen.plan_voice_compiler import Span

    monkeypatch.setenv("STEP01_ROUTE_A_PLANB_CROSS_SHOT", "1")
    novel = "屋外安静。恰在此时，‘哗啦’一声，窗边的木箱跌落。守卫说：“慢走！”"
    novel = novel.replace("‘", "“").replace("’", "”")
    _, old_menu = lpt._source_menu(novel, CAP)
    monkeypatch.setenv("STEP01_PLANB_CONTINUOUS_NARRATION", "1")
    _, menu = lpt._source_menu(novel, CAP)
    assert all(menu[k] == v for k, v in old_menu.items())
    full = "恰在此时，“哗啦”一声，窗边的木箱跌落。"
    match = next((k for k, (a,b) in menu.items() if novel[a:b] == full), None)
    assert match and match not in old_menu
    assert not route._voice_feasibility(novel, Span(*menu[match]), "spoken", CAP)[0]
    assert any(novel[a:b] == "慢走！" for a,b in menu.values())

def test_trial33_complete_source_budget_pressure_is_advisory(monkeypatch):
    from step01_script_gen import lightweight_plan_two_stage as lpt
    from tests.step01_script_gen.test_route_a_planB_cross_shot import ANON_QUOTE_24

    monkeypatch.setenv("STEP01_ROUTE_A_PLANB_CROSS_SHOT", "1")
    monkeypatch.setenv("STEP01_PLANB_CONTINUOUS_NARRATION", "1")
    novel = ANON_QUOTE_24 + "值班员说：“已经核查。”"
    _, menu = lpt._source_menu(novel, CAP)
    narration_ref = next(k for k,(a,b) in menu.items() if novel[a:b] == ANON_QUOTE_24)
    speech_ref = next(k for k,(a,b) in menu.items() if novel[a:b] == "已经核查。")
    draft = {"characters": ["值班员"], "fatal_victims": [],
             "events": [{"id": "E1", "kind": "推进", "summary": "核查"}],
             "facts": [{"id": "F1", "event_id": "E1", "claim": "核查完成",
                        "source_ids": [narration_ref, speech_ref], "requirements": [
                            {"id": "R1", "statement": "检查活动的完整情况", "delivery": "narration",
                             "speaker": "", "source_id": narration_ref, "anchor_id": ""},
                            {"id": "R2", "statement": "已经核查。", "delivery": "spoken",
                             "speaker": "值班员", "source_id": speech_ref, "anchor_id": ""},
                        ]}]}
    catalog = route.skeleton_selection_catalog(draft, menu, novel, CAP)
    risks = route.skeleton_refinement_risks(draft, catalog, novel, menu, CAP, 20)
    row = next(r for r in risks if r["requirement_id"] == "R1")
    assert "source_coverage_budget_pressure" in row["reasons"], risks
    evidence = row["coverage_budget_pressure"]
    assert evidence["current_pool_lower_bound_sec"] <= 20 < evidence["provisional_source_total_sec"]
    assert not route.skeleton_refinement_required(risks)
    assert [r["requirement_id"] for r in route.prioritized_skeleton_refinement_risks(risks)] == ["R1"]
    prompt = lpt._carrier_refinement_prompt("risk", draft, risks, menu=menu, novel=novel, cap=CAP, budget=20)
    assert "完整来源预算预警" in prompt
    assert "不得把只剩前半段" in prompt
    assert "预算目标实际声量对照" in prompt and "actual_shorter_split_candidates" in prompt
    assert "增加 visual 不会节省声音" in prompt and "直接改成一条 visual" in prompt
    unchanged, *_ = route.apply_carrier_refinement(draft, {"replacements": [], "kept_requirement_ids": ["R1"]},
                                                  [row], menu, novel, CAP, 20)
    assert unchanged == draft
    # A known read-only non-target keep is a redundant declaration, not a
    # widened edit grant. Mandatory/unknown/duplicate keeps and edits still fail.
    normalized, _, notes, _ = route.apply_carrier_refinement(
        draft, {"replacements": [], "kept_requirement_ids": ["R1", "R2"]},
        [row], menu, novel, CAP, 20,
    )
    assert normalized == draft
    assert {"code": "carrier_refinement_ignored_redundant_keep", "requirement_ids": ["R2"]} in notes
    for invalid in (["R1", "unknown"], ["R1", "R2", "R2"]):
        with pytest.raises(route.VoiceCompileError, match="kept_requirement_ids"):
            route.apply_carrier_refinement(draft, {"replacements": [], "kept_requirement_ids": invalid},
                                           [row], menu, novel, CAP, 20)
    with pytest.raises(route.VoiceCompileError, match="R2"):
        route.apply_carrier_refinement(draft, {"replacements": [{"requirement_id": "R2", "parts": [draft["facts"][0]["requirements"][1]]}],
                                              "kept_requirement_ids": ["R1"]}, [row], menu, novel, CAP, 20)
    # A provisional voice lock can fit the sound ceiling while the actual
    # chapter packing reserve still needs early semantic attention.
    compiled = route.prepare(draft, novel, menu, CAP, 100)
    limit = compiled.lock.total_sec + 0.5
    monkeypatch.setattr(route, "stage1_budget_profile", lambda *args, **kwargs: {"budget_kind": "chapter"})
    risks = route.skeleton_refinement_risks(draft, catalog, novel, menu, CAP, limit)
    row = next(r for r in risks if r["requirement_id"] == "R1")
    projection = row["coverage_budget_pressure"]
    assert projection["provisional_source_total_sec"] < limit < projection["capacity_projection_sec"]
    assert projection["capacity_reserve"]["voice_mounts_est"] == 2
    assert not route.skeleton_refinement_required(risks)
    # A hard minimum-pool budget violation must not silence the broader
    # source-coverage warning or its refinement targets.
    hard_risks = route.skeleton_refinement_risks(draft, catalog, novel, menu, CAP, 1)
    hard_row = next(r for r in hard_risks if r["requirement_id"] == "R1")
    assert {"chapter_voice_budget_infeasible", "source_coverage_budget_pressure"} <= set(hard_row["reasons"])
    assert route.skeleton_refinement_required(hard_risks)
    hard_prompt = lpt._carrier_refinement_prompt("risk", draft, hard_risks, menu=menu, novel=novel, cap=CAP, budget=1)
    assert "只把旧长来源原样填进 replacements" in hard_prompt and "完整来源预算预警" in hard_prompt

def test_mixed_hard_risk_does_not_hide_whole_chapter_pressure(monkeypatch):
    from step01_script_gen import lightweight_plan_two_stage as lpt
    from tests.step01_script_gen.test_route_a_planB_cross_shot import ANON_QUOTE_24

    monkeypatch.setenv("STEP01_ROUTE_A_PLANB_CROSS_SHOT", "1")
    monkeypatch.setenv("STEP01_PLANB_CONTINUOUS_NARRATION", "1")
    novel = ANON_QUOTE_24 + "\n值班员说：“已经核查。”\n主管！\n院内人群围观。"
    _, menu = lpt._source_menu(novel, CAP)
    refs = {novel[a:b]: k for k, (a, b) in menu.items()}
    ns, ss, ex, short = (refs[x] for x in (ANON_QUOTE_24, "已经核查。", "主管！", "院内人群围观。"))
    draft = {"characters": ["值班员"], "fatal_victims": [],
             "events": [{"id": "E1", "kind": "推进", "summary": "核查"}],
             "facts": [{"id": "F1", "event_id": "E1", "claim": "核查情况",
                        "source_ids": [ns, ss, ex, short], "requirements": [
                            {"id": "R1", "statement": "完整核查情况", "delivery": "narration",
                             "speaker": "", "source_id": ns, "anchor_id": ""},
                            {"id": "R2", "statement": "已经核查。", "delivery": "spoken",
                             "speaker": "值班员", "source_id": ss, "anchor_id": ""},
                            {"id": "R3", "statement": "主管！", "delivery": "spoken",
                             "speaker": "值班员", "source_id": ex, "anchor_id": ""},
                            {"id": "R4", "statement": "院内人群围观。", "delivery": "narration",
                             "speaker": "", "source_id": short, "anchor_id": ""},
                        ]}]}
    cat = route.skeleton_selection_catalog(draft, menu, novel, CAP)
    risks = route.skeleton_refinement_risks(draft, cat, novel, menu, CAP, 20)
    priorities = {row["requirement_id"]: row for row in route.prioritized_skeleton_refinement_risks(risks)}
    assert set(priorities) == {"R1", "R3", "R4"}, risks
    assert priorities["R4"]["coverage_budget_pressure"]["source_estimate_sec"] < CAP
    assert "no_eligible_individual_source" in priorities["R3"]["reasons"]
    assert "source_coverage_budget_pressure" in priorities["R1"]["reasons"]
    assert priorities["R1"]["coverage_budget_pressure"]["provisional_diagnostic_codes"]
    assert route.skeleton_refinement_required(risks)
    prompt = lpt._carrier_refinement_prompt("risk", draft, list(priorities.values()), menu=menu,
                                            novel=novel, cap=CAP, budget=20)
    assert "同时解决局部硬问题与全章预算" in prompt and "不是证明无解" in prompt
    assert "名义声量" in prompt and "不是可节省秒数" in prompt


def test_trial34_co_source_only_exact_locked_adjacent_evidence(monkeypatch):
    from step01_script_gen import lightweight_plan_two_stage as lpt
    from tests.step01_script_gen.test_route_a_planB_cross_shot import ANON_QUOTE_24, _enable_planb, _menu_ref

    _enable_planb(monkeypatch)
    monkeypatch.setenv("STEP01_PLANB_CONTINUOUS_NARRATION", "1")
    visual = "守卫抬起灯笼。"
    novel = visual + "“" + ANON_QUOTE_24 + "”"
    _, menu = lpt._source_menu(novel, CAP)
    vref = _menu_ref(novel, menu, visual)
    sref = _menu_ref(novel, menu, ANON_QUOTE_24)
    stage1 = {"characters": ["守卫"], "fatal_victims": [],
              "events": [{"id": "E1", "summary": "守卫抬灯后说明", "kind": "推进"}],
              "facts": [{"id": "F1", "event_id": "E1", "claim": "守卫抬灯并说明",
                         "source_ids": [vref, sref], "requirements": [
                             {"id": "R1", "statement": visual, "delivery": "visual",
                              "speaker": "", "source_id": vref, "anchor_id": ""},
                             {"id": "R2", "statement": ANON_QUOTE_24, "delivery": "spoken",
                              "speaker": "守卫", "source_id": sref, "anchor_id": ""},
                         ]}]}
    prep = route.prepare(stage1, novel, menu, CAP, 680)
    assert prep.lock.units[0].cross_shot_spans
    data = {"unsupported_fact_ids": [], "shot_beats": [
        {"event_id": "E1", "text": visual, "purpose": "说明", "source_id": vref,
         "voice_id": "V1", "visual_ids": ["R1"], "fatal_victims": []}
    ], "end_hook": "", "hook_voice_ids": []}
    assert route.bind_diagnostics(data, prep, menu, novel)["issues"]
    changed, augmented, notes = route.stage2_co_source_menu(data, prep, menu, novel, normalize=True)
    assert len(notes) == 1 and changed["shot_beats"][0]["source_id"].startswith("@ctx:")
    assert not route.bind_diagnostics(changed, prep, augmented, novel)["issues"]
    _, readback, _ = route.stage2_co_source_menu(changed, prep, menu, novel)
    assert augmented == readback
    assert not route.bind_diagnostics(changed, prep, readback, novel)["issues"]
    # Caller cannot widen the span or introduce a guessed ref; only exact
    # frozen anchor-based derivation is accepted on readback.
    tampered = copy.deepcopy(changed)
    tampered["shot_beats"][0]["source_id"] = "@ctx:0:1"
    _, invalid, _ = route.stage2_co_source_menu(tampered, prep, menu, novel)
    assert invalid == menu
    assert route.bind_diagnostics(tampered, prep, invalid, novel)["issues"]
    echoed, entries, proposed = route.stage2_co_source_menu(changed, prep, menu, novel, normalize=True)
    assert echoed == changed and entries == augmented and not proposed
    for corrupt in ("event", "visual", "fatal", "foreign_text", "forged_ctx"):
        raw = copy.deepcopy(data)
        current_novel = novel
        if corrupt == "event":
            raw["shot_beats"][0]["event_id"] = "E2"
        elif corrupt == "visual":
            raw["shot_beats"][0]["visual_ids"] = ["R1", "foreign"]
        elif corrupt == "fatal":
            raw["shot_beats"][0]["fatal_victims"] = ["守卫"]
        elif corrupt == "foreign_text":
            # Replace the gap punctuation with a real character.
            current_novel = novel[:len(visual)] + "新" + novel[len(visual)+1:]
        else:
            raw["shot_beats"][0]["source_id"] = "@ctx:0:1"
        result, entries, proposed = route.stage2_co_source_menu(raw, prep, menu, current_novel, normalize=True)
        assert not proposed and result == raw and entries == menu

def test_trial34_narration_only_episode_requires_verified_full_partition(monkeypatch):
    from step01_script_gen import lightweight_plan as lw, episode_split as split
    from step01_script_gen import lightweight_plan_two_stage as lpt
    from step01_v2 import episodes
    from step01_v2.production import admit_production_plan
    from tests.step01_script_gen.test_route_a_planB_cross_shot import ANON_QUOTE_24, _TwoStageSvc, _enable_planb

    _enable_planb(monkeypatch)
    monkeypatch.setenv("STEP01_PLANB_CONTINUOUS_NARRATION", "1")
    novel = ANON_QUOTE_24 + "守卫说：“" + ANON_QUOTE_24 + "”"
    _, menu = lpt._source_menu(novel, CAP)
    refs = [k for k, (a,b) in menu.items() if novel[a:b] == ANON_QUOTE_24]
    assert len(refs) == 2
    narr, spoken = refs
    stage1 = {"characters": ["守卫"], "fatal_victims": [],
              "events": [{"id": "E1", "summary": "背景交代", "kind": "背景"},
                         {"id": "E2", "summary": "守卫发言", "kind": "推进"}],
              "facts": [{"id": "F1", "event_id": "E1", "claim": "背景说明", "source_ids": [narr],
                         "requirements": [{"id": "R1", "statement": ANON_QUOTE_24, "delivery": "narration",
                                           "speaker": "", "source_id": narr, "anchor_id": ""}]},
                        {"id": "F2", "event_id": "E2", "claim": "守卫发言", "source_ids": [spoken],
                         "requirements": [{"id": "R2", "statement": ANON_QUOTE_24, "delivery": "spoken",
                                           "speaker": "守卫", "source_id": spoken, "anchor_id": ""}]}]}
    stage2 = {"unsupported_fact_ids": [], "shot_beats": [
        {"event_id": "E1", "text": "背景说明", "purpose": "铺垫", "source_id": narr,
         "voice_id": "V1", "visual_ids": [], "fatal_victims": []},
        {"event_id": "E2", "text": "守卫发言", "purpose": "推进", "source_id": spoken,
         "voice_id": "V2", "visual_ids": [], "fatal_victims": []}
    ], "end_hook": "", "hook_voice_ids": []}
    result = lw.generate_lightweight_outline_result(novel, service=_TwoStageSvc(stage1, stage2), budget_max=680)
    assert result["executable"], result.get("failure")
    parent = result["plan"]
    schedule = split.plan_episodes(novel, parent, comfort_sec=35, hard_max_sec=40, min_sec=10, max_count=4)
    assert schedule["episode_count"] == 2 and not schedule["over_max_count_cap"]
    children = [split.build_episode_subplan(parent, spec, novel, episode_count=2) for spec in schedule["episodes"]]
    first = children[0]
    assert not first["dialogue_lines"] and first["narration_lines"]
    with pytest.raises(ValueError, match="plan_no_dialogue_lines"):
        admit_production_plan(first, novel)
    bundle = admit_production_plan(first, novel, episode_partition=(parent, schedule, children))
    assert bundle["admitted"] and bundle["voice_index"] and not bundle["executability_problems"]
    # No fabricated subset or hidden loss of other episode's speech.
    for corrupt in ("missing_child", "duplicate_child", "over_budget", "forged_child", "parent_no_spoken"):
        base, sch, parts = copy.deepcopy((parent, schedule, children))
        child = first
        if corrupt == "missing_child":
            parts.pop()
        elif corrupt == "duplicate_child":
            parts[1] = parts[0]
        elif corrupt == "over_budget":
            sch["episodes"][0]["est_sec"] = 999
        elif corrupt == "forged_child":
            child = copy.deepcopy(first)
            child["episode_context"]["parent_beats"] = ["b02"]
        else:
            base["dialogue_lines"] = []
        with pytest.raises(ValueError):
            episodes.verify_narration_episode_partition(child, novel, (base, sch, parts))
    monkeypatch.delenv("STEP01_PLANB_CONTINUOUS_NARRATION")
    assert not split.route_a_narration_subset_parent(parent, novel)

def test_trial36_explicit_compound_mounts_are_split_but_never_inferred(monkeypatch):
    monkeypatch.setenv("STEP01_ROUTE_A_PLANB_CROSS_SHOT", "1")
    monkeypatch.setenv("STEP01_PLANB_CONTINUOUS_NARRATION", "1")
    a = "守卫记得昨日发生过事故"
    visual = "今天大门已关闭"
    b = "明日必须重新清点货物。"
    spoken = "不能离开。"
    prose = a + "，" + visual + "，" + b
    novel = prose + "守卫说：“" + spoken + "”"
    def interval(text):
        start = novel.index(text)
        return start, start + len(text)

    menu = {"@1": interval(prose), "@1.1": interval(a), "@1.2": interval(b),
            "@1.3": interval(visual), "@2": interval(spoken)}
    draft = {
        "characters": ["守卫"], "fatal_victims": [],
        "events": [{"id": "E1", "summary": "守卫交代事故", "kind": "推进"}],
        "facts": [{"id": "F1", "event_id": "E1", "claim": "事故后关闭大门",
                   "source_ids": ["@1", "@2"], "requirements": [
                       {"id": "R1", "statement": a, "delivery": "narration", "speaker": "", "source_id": "@1.1", "anchor_id": ""},
                       {"id": "R2", "statement": b, "delivery": "narration", "speaker": "", "source_id": "@1.2", "anchor_id": ""},
                       {"id": "R3", "statement": visual, "delivery": "visual", "speaker": "", "source_id": "@1.3", "anchor_id": ""},
                       {"id": "R4", "statement": spoken, "delivery": "spoken", "speaker": "守卫", "source_id": "@2", "anchor_id": ""},
                   ]}]
    }
    prep = route.prepare(draft, novel, menu, CAP, 680)
    assert len(prep.lock.units) == 3
    data = {"unsupported_fact_ids": [], "shot_beats": [
        {"event_id": "E1", "text": "门已关闭，守卫在门旁", "purpose": "铺垫", "source_id": "@1",
         "voice_id": "V1,V2", "visual_ids": ["R3"], "fatal_victims": []},
        {"event_id": "E1", "text": "守卫发言", "purpose": "推进", "source_id": "@2",
         "voice_id": "V3", "visual_ids": [], "fatal_victims": []}
    ], "end_hook": "", "hook_voice_ids": []}
    result, notes = route.split_declared_stage2_voice_mounts(data, prep, menu, novel)
    assert len(notes) == 1
    assert [x["voice_id"] for x in result["shot_beats"]] == ["V1", "V2", "V3"]
    assert result["shot_beats"][0] == {**data["shot_beats"][0], "voice_id": "V1"}
    assert result["shot_beats"][1]["source_id"] == "@1.2"
    assert result["shot_beats"][1]["visual_ids"] == [] and result["shot_beats"][1]["fatal_victims"] == []
    assert not route.bind_diagnostics(result, prep, menu, novel)["issues"]
    catalog = route.stage2_visual_mount_catalog(prep, menu, novel, 680)
    # @1 includes both other locked voices, so pairing may use the exact
    # adjacent source context but must not swallow a separate locked unit.
    assert catalog["soft_max_standalone_visual_beats"] > 0
    for row in catalog["co_mount_suggestions"]:
        assert row["event_id"] == "E1"
        assert all(x["voice_id"] != "V3" for x in row["compatible_voice_mounts"])
    for invalid in ("missing", "rewound", "duplicate", "foreign_event", "fatalities", "wrong_source"):
        bad = copy.deepcopy(data)
        beat = bad["shot_beats"][0]
        if invalid == "missing":
            beat["voice_id"] = "V1"
        elif invalid == "rewound":
            beat["voice_id"] = "V2,V1"
        elif invalid == "duplicate":
            beat["voice_id"] = "V1,V2,V2"
        elif invalid == "foreign_event":
            beat["event_id"] = "E2"
        elif invalid == "fatalities":
            beat["fatal_victims"] = ["守卫"]
        else:
            beat["source_id"] = "@2"
        raw, repairs = route.split_declared_stage2_voice_mounts(bad, prep, menu, novel)
        assert raw == bad and not repairs

def test_trial37_visual_only_and_frozen_fact_single_envelope_co_source(monkeypatch):
    monkeypatch.setenv("STEP01_ROUTE_A_PLANB_CROSS_SHOT", "1")
    monkeypatch.setenv("STEP01_PLANB_CONTINUOUS_NARRATION", "1")
    children = "门口的孩子跑来跑去。"
    voice = "天气酷热众人疲乏"
    gap = "，除非要下地，"
    adults = "都在阴凉处休息。"
    farmer = "老农牵牛回家。"
    sun = "远处红日半没天边。"
    speech = "天快黑了。"
    full = voice + gap + adults
    novel = children + full + farmer + sun + "老农说：“" + speech + "”"
    def interval(text):
        i = novel.index(text)
        return i, i + len(text)
    menu = {"@1": interval(children), "@2": interval(full), "@2.1": interval(voice),
            "@2.2": interval(adults), "@3": interval(farmer), "@4": interval(sun),
            "@5": interval(speech), "@2.3": interval(gap.strip("，"))}
    def req(rid, text, delivery, ref, speaker=""):
        return {"id": rid, "statement": text, "delivery": delivery, "speaker": speaker,
                "source_id": ref, "anchor_id": ""}
    stage1 = {"characters": ["老农"], "fatal_victims": [],
              "events": [{"id": "E1", "summary": "村中黄昏", "kind": "铺垫"}],
              "facts": [{"id": "F1", "event_id": "E1", "claim": "村中景象",
                         "source_ids": ["@1", "@2", "@3", "@4", "@5"],
                         "requirements": [req("R1", children, "visual", "@1"),
                                          req("R2", voice, "narration", "@2.1"),
                                          req("R3", adults, "visual", "@2.2"),
                                          req("R4", farmer, "visual", "@3"),
                                          req("R5", sun, "visual", "@4"),
                                          req("R6", speech, "spoken", "@5", "老农")]}]}
    def beat(source, vid, visuals, desc):
        return {"event_id": "E1", "text": desc, "purpose": "铺陈", "source_id": source,
                "voice_id": vid, "visual_ids": visuals, "fatal_victims": []}
    data = {"unsupported_fact_ids": [], "shot_beats": [
        beat("@1", "V1", ["R1", "R3"], "孩子奔跑，众人在阴凉处休息。"),
        beat("@3", "", ["R4", "R5"], "老农牵牛，远处红日渐落。"),
        beat("@5", "V2", [], "老农说话。")], "end_hook": "", "hook_voice_ids": []}
    prep = route.prepare(stage1, novel, menu, CAP, 680)
    out, augmented, notes = route.stage2_co_source_menu(data, prep, menu, novel, normalize=True)
    assert len(notes) == 2 and notes[0]["frozen_fact_bridge"]["fact_id"] == "F1"
    assert "frozen_fact_bridge" not in notes[1]
    assert not route.bind_diagnostics(out, prep, augmented, novel)["issues"]
    _, reread, _ = route.stage2_co_source_menu(out, prep, menu, novel)
    assert reread == augmented
    for altered in ("no_parent", "other_obligation"):
        bad = copy.deepcopy(stage1)
        if altered == "no_parent":
            bad["facts"][0]["source_ids"] = ["@1", "@2.1", "@2.2", "@3", "@4", "@5"]
        else:
            bad["facts"][0]["requirements"].append(req("R7", gap.strip("，"), "visual", "@2.3"))
        broken = route.prepare(bad, novel, menu, CAP, 680)
        repaired, _, changes = route.stage2_co_source_menu(data, broken, menu, novel, normalize=True)
        assert repaired["shot_beats"][0] == data["shot_beats"][0]
        assert all(n["beat_index"] != 0 for n in changes)
    # The explicit existing full context can be selected as-is, including
    # content between the locked anchors; no synthetic bridge is needed.
    whole_menu = {**menu, "@extra": (0, interval(adults)[1])}
    result, _, notes = route.stage2_co_source_menu(data, prep, whole_menu, novel, normalize=True)
    assert result["shot_beats"][0]["source_id"] == "@extra" and notes[0]["existing_exact_source"]

def test_diagnostic38_original_availability_assertion_refuted_only_with_complete_frame_proof():
    import json
    from step01_script_gen.director_closure import director_availability_original_assertion_refutation as refute
    from step01_script_gen.orchestrator.repair_accept import _director_g1_closure
    from step01_script_gen.quality_issues import Issue

    owner, actor_id = "持伞人", "actor"
    def prop(pid, state, label):
        return {"id": pid, "state": state, "appearance": label,
                ("worn_by" if state == "worn" else "holder"): owner, "space_id": "deck", "region_id": "bow"}
    def missing(pid, label):
        return {"id": pid, "label": label, "state": "not_present", "frame": "ff"}
    located = [prop("pin", "worn", "发饰"), prop("umbrella", "held", "雨伞")]
    layout = [{"name": owner, "presence": "present", "on_screen": True,
               "support": {"id": "deck", "region_id": "bow"}}]
    view = {"explicit_visible_actor_ids": [actor_id], "scopes": [
        {"space_id": "deck", "coverage": "full", "included_regions": ["bow"], "excluded_regions": []}]}
    shot = {"index": 5, "keyframes": [{"t_sec": 0.8, "desc": "持伞人出现"}],
            "frame_prop_states": {"ff": [], "kfs": [copy.deepcopy(located)], "lf": copy.deepcopy(located)},
            "director_prop_availability": [missing("pin", "发饰"), missing("umbrella", "雨伞")],
            "frame_layouts": {"ff": [], "kfs": [copy.deepcopy(layout)], "lf": copy.deepcopy(layout)},
            "director_frame_views": {"ff": {**view, "explicit_visible_actor_ids": []},
                                     "kfs": [copy.deepcopy(view)], "lf": copy.deepcopy(view)},
            "director_state_delta": {"status": "changed", "changes": [
                {"frame": "kf0", "kind": "actor_location", "id": actor_id, "label": owner,
                 "before": {"state": "absent"}, "after": {"space_id": "deck", "region_id": "bow"}},
                *[{"frame": "kf0", "kind": "prop_state", "id": p["id"], "label": p["appearance"],
                   "before": {"state": "not_present"}, "after": {"state": p["state"], "actor_id": actor_id}}
                  for p in located],
            ]}}
    issue = Issue(code="model_audit_PROP_CONTINUITY", severity="visual_risk", message="所称记录在该帧不存在",
                  shot_id="5", frame_id="kf0", entity_id=owner, field_path="director_prop_availability",
                  evidence=json.dumps({"id": "pin", "label": "发饰", "state": "not_present", "frame": "kf0"}, ensure_ascii=False),
                  repair_targets=[{"shot_id": "5", "field_path": "director_prop_availability"}])
    proof = refute(shot, issue)
    assert proof and proof["prop_states"] == {"pin": "worn", "umbrella": "held"}
    from step01_script_gen.orchestrator.final_audit import _filter_director_original_availability_refutations
    record = {"code": "PROP_CONTINUITY", "severity": "blocking", "shot_id": "5", "frame_id": "kf0",
              "entity_id": owner, "field_path": "director_prop_availability",
              "evidence": issue.evidence, "repair_targets": issue.repair_targets}
    unknown = {**record, "evidence": "泛化说明"}
    inputs = [record, unknown]
    kept, rejected = _filter_director_original_availability_refutations(inputs, {
        "shots": [shot], "step01_v2_source_sha256": "frozen"})
    assert kept == [unknown] and rejected[0]["issue"] == record
    assert _filter_director_original_availability_refutations(inputs, {"shots": [shot]}) == (inputs, [])
    old = {"shots": [copy.deepcopy(shot)]}
    new = copy.deepcopy(old)
    new["shots"][0]["ff_desc"] = "画面内容细化"
    assert _director_g1_closure(old, new, issue, audit_verified_shots={"5"})["criterion"] == "original_assertion_refuted"
    assert _director_g1_closure(old, new, issue, audit_verified_shots=set()) is None
    for failure in ("real_wrong_availability", "missing_positive", "other_prop", "lf_wrong",
                    "duplicate", "wrong_owner", "wrong_space", "offscreen", "hidden_in_view", "time_drift", "delta_changed"):
        bad = copy.deepcopy(new)
        b = bad["shots"][0]
        if failure == "real_wrong_availability":
            b["director_prop_availability"].append({**missing("pin", "发饰"), "frame": "kf0"})
        elif failure == "missing_positive":
            b["frame_prop_states"]["kfs"][0].pop(0)
        elif failure == "other_prop":
            b["frame_prop_states"]["kfs"][0].pop(1)
        elif failure == "lf_wrong":
            b["frame_prop_states"]["lf"][1]["state"] = "placed"
        elif failure == "duplicate":
            b["frame_prop_states"]["lf"].append(copy.deepcopy(located[0]))
        elif failure == "wrong_owner":
            b["frame_prop_states"]["lf"][0]["worn_by"] = "别人"
        elif failure == "wrong_space":
            b["frame_layouts"]["lf"][0]["support"]["region_id"] = "stern"
        elif failure == "offscreen":
            b["frame_layouts"]["lf"][0]["on_screen"] = False
        elif failure == "hidden_in_view":
            b["director_frame_views"]["lf"]["explicit_visible_actor_ids"] = []
        elif failure == "time_drift":
            b["keyframes"][0]["t_sec"] = 0.9
        else:
            b["director_state_delta"]["changes"][1]["after"]["state"] = "held"
        assert _director_g1_closure(old, bad, issue, audit_verified_shots={"5"}) is None, failure

def test_diagnostic40_inherited_scale_prune_only_unused_added_region_and_never_resize():
    from step01_v2.author_skeleton import prune_unused_inherited_scale_regions, validate_author_skeleton
    from step01_v2.authoring import compile_with_local_repair
    from step01_v2.compiler import SpatialIrError
    from step01_v2.handoff import native_opening_issues
    from tests.step01_v2.test_r10_two_stage_author import _skeleton_from_ir
    from tests.step01_v2.test_r9_2_1_scale_order_and_repair import _make_undersized_vehicle_ir

    ir, plan = _make_undersized_vehicle_ir()
    skeleton = _skeleton_from_ir(ir)
    opening = {k: copy.deepcopy(skeleton[k]) for k in ("spaces", "scene_objects", "actors", "props", "initial")}
    boat = next(x for x in opening["spaces"] if x["id"] == "boat_space")
    boat["regions"] = boat["regions"][:2]
    assert native_opening_issues(skeleton, opening) == []
    assert any(e["code"] == "INVALID_FUNCTIONAL_SCALE" for e in validate_author_skeleton(skeleton, plan))
    fixed, notes = prune_unused_inherited_scale_regions(skeleton, plan, opening)
    assert notes[0]["removed_region_ids"] == ["stern"]
    assert fixed["scene_objects"] == skeleton["scene_objects"] and fixed["shots"] == skeleton["shots"]
    assert next(x for x in fixed["spaces"] if x["id"] == "boat_space") == boat
    assert not validate_author_skeleton(fixed, plan) and not native_opening_issues(fixed, opening)
    # Cannot remove a region actually referenced, nor modify existing size.
    referenced = copy.deepcopy(skeleton)
    referenced["shots"][0]["region_id"] = "stern"
    unchanged, notes = prune_unused_inherited_scale_regions(referenced, plan, opening)
    assert unchanged == referenced and not notes
    changed_asset = copy.deepcopy(skeleton)
    changed_asset["scene_objects"][0]["width_m"] = 1.9
    unchanged, notes = prune_unused_inherited_scale_regions(changed_asset, plan, opening)
    assert unchanged == changed_asset and not notes
    # An originally sufficiently large vehicle may reveal legitimate regions.
    allowed = copy.deepcopy(skeleton)
    allowed["scene_objects"][0]["width_m"] = 1.9
    larger_opening = copy.deepcopy(opening)
    larger_opening["scene_objects"][0]["width_m"] = 1.9
    unchanged, notes = prune_unused_inherited_scale_regions(allowed, plan, larger_opening)
    assert unchanged == allowed and not notes
    calls = []
    def patch(packet):
        calls.append(packet)
        raise AssertionError("must not request a frozen asset resize")
    with pytest.raises(SpatialIrError) as exc:
        compile_with_local_repair(ir, plan, patch, native_opening=opening)
    assert exc.value.code == "INHERITED_FUNCTIONAL_SCALE_CONFLICT" and not calls
    bad_ir = copy.deepcopy(ir)
    bad_ir["scene_objects"][0]["width_m"] = 1.9
    with pytest.raises(SpatialIrError) as exc:
        compile_with_local_repair(bad_ir, plan, patch, native_opening=opening)
    assert exc.value.code == "HANDOFF_STATE_MISMATCH" and not calls


def test_actor_identity_proof_scope_and_duplicate_physical_actor():
    import hashlib
    from shared.plan_cache import plan_digest
    from step01_v2.actor_identity import SCHEMA, actor_identity_lookup, verify_identity_proof
    from step01_v2.compiler import SpatialIrError

    novel = "The masked woman lifted her mask. Her name was Alice."
    voice = {"stage1": {"characters": ["Alice", "masked woman"]},
             "lock": {"source_revision": hashlib.sha256(novel.encode()).hexdigest(),
                      "facts": [{"uid": "F1", "sources": [{"start": 0, "end": len(novel)}]}]}}
    plan = {"voice_contract": voice, "lightweight_plan": {"route": "two_stage_v2",
            "voice_lock_sha256": plan_digest(voice)}}
    body = {"schema": SCHEMA, "source_sha256": voice["lock"]["source_revision"],
            "voice_lock_sha256": plan_digest(voice), "review_call_id": "independent-1",
            "groups": [{"canonical": "Alice", "aliases": ["masked woman"], "evidence": [
                {"fact_id": "F1", "start": 4, "end": 16, "excerpt": novel[4:16]},
                {"fact_id": "F1", "start": 46, "end": 51, "excerpt": novel[46:51]},
            ]}]}
    proof = {**body, "proof_sha256": plan_digest(body)}
    assert verify_identity_proof(proof, plan, novel) == proof
    inherited = [{"id": "a_old", "name": "masked woman"}]
    lookup, labels = actor_identity_lookup(inherited, plan, proof)
    assert lookup == {"masked woman": "a_old", "Alice": "a_old"}
    assert labels == {"masked woman": "Alice", "Alice": "Alice"}
    assert actor_identity_lookup(inherited, plan, None)[0] == {"masked woman": "a_old"}
    with pytest.raises(SpatialIrError) as exc:
        actor_identity_lookup(inherited + [{"id": "a_new", "name": "Alice"}], plan, proof)
    assert exc.value.code == "DUPLICATE_ACTOR_IDENTITY"
    for damage in ("digest", "scope", "excerpt", "overlap"):
        bad = copy.deepcopy(body)
        if damage == "scope":
            bad["voice_lock_sha256"] = "another chapter"
        elif damage == "excerpt":
            bad["groups"][0]["evidence"][0]["excerpt"] = "X" * 12
        elif damage == "overlap":
            bad["groups"].append(copy.deepcopy(bad["groups"][0]))
        bad["proof_sha256"] = "tampered" if damage == "digest" else plan_digest(bad)
        with pytest.raises(SpatialIrError) as exc:
            verify_identity_proof(bad, plan, novel)
        assert exc.value.code == "ACTOR_IDENTITY_PROOF_INVALID", damage


def test_actual_skeleton_schema_drift_is_retryable_not_keyerror():
    from step01_v2.author_skeleton import validate_author_skeleton
    drift = {"skill_id": "director_ir_pass1_skeleton_v1", "outputs": {"required_keys": ["spaces", "actors"]}}
    issues = validate_author_skeleton(drift, {})
    assert len(issues) == 1 and issues[0]["code"] == "SKELETON_ROOT_MISSING"
    assert "concrete IR instance" in issues[0]["message"]


def test_identity_review_binds_exact_spans_and_projects_consumer_aliases(tmp_path, monkeypatch):
    import hashlib
    import json
    from types import SimpleNamespace
    from shared.plan_cache import plan_digest
    from shared.prompt_facts import _character_lookup, _resolve_character
    from step01_v2.actor_identity import (
        bind_identity_review, bind_identity_review_refs, identity_evidence_catalog, identity_overlap_feedback,
        load_identity_proof, proof_path, project_actor_roster, review_actor_identities,
    )
    from step01_v2.production import CallBudget
    from step01_v2.compiler import SpatialIrError
    import _text_gen

    novel = "The masked woman lifted her mask. Her name was Alice."
    voice = {"stage1": {"characters": ["Alice"]}, "lock": {
        "source_revision": hashlib.sha256(novel.encode()).hexdigest(),
        "facts": [{"uid": "F1", "sources": [{"start": 0, "end": len(novel)}]}],
    }}
    plan = {"voice_contract": voice, "lightweight_plan": {"route": "two_stage_v2",
            "voice_lock_sha256": plan_digest(voice)}}
    response = {"groups": [{"canonical": "Alice", "aliases": ["masked woman"],
                            "source_excerpts": ["masked woman", "name was Alice"]}]}
    catalog = identity_evidence_catalog(plan, novel)
    refs = [ref for ref, row in catalog.items() if row["excerpt"] in
            ("The masked woman lifted her mask.", "Her name was Alice.")]
    assert len(refs) == 2
    ref_response = {"groups": [{"canonical": "Alice", "aliases": ["masked woman"], "source_refs": refs}]}
    assert bind_identity_review_refs(ref_response, call_id="catalog-proof", plan=plan, novel_text=novel)["groups"]
    with pytest.raises(SpatialIrError):
        bind_identity_review_refs({"groups": [{**ref_response["groups"][0], "source_refs": [refs[0], "fake"]}]},
                                  call_id="bad", plan=plan, novel_text=novel)
    calls = []
    def generate(req):
        calls.append(req)
        return SimpleNamespace(success=True, truncated=False, call_id="real-record-witness", text=json.dumps(ref_response))
    monkeypatch.setattr(_text_gen, "create_service", lambda: SimpleNamespace(generate=generate))
    budget = CallBudget(1)
    proof = review_actor_identities(plan, novel, budget=budget)
    assert len(calls) == 1 and budget.total_model_calls == 1
    assert calls[0].json_schema["name"] == "director_actor_identity_review"
    assert "source_refs" in calls[0].user_prompt
    assert "masked woman" in proof["groups"][0]["evidence"][0]["excerpt"]
    assert load_identity_proof(tmp_path, plan, novel) is None
    proof_path(tmp_path, plan).write_text(json.dumps(proof), encoding="utf8")
    assert load_identity_proof(tmp_path, plan, novel) == proof
    assert bind_identity_review({"groups": []}, call_id="no-alias-review", plan=plan,
                               novel_text=novel)["groups"] == []
    for bad in ("wrong word", "The"):
        reply = copy.deepcopy(response)
        reply["groups"][0]["source_excerpts"][0] = bad
        with pytest.raises(SpatialIrError):
            bind_identity_review(reply, call_id="invalid", plan=plan, novel_text=novel)
    old = [{"identifier": "masked woman"}, {"identifier": "Bob"}]
    aliases = {name: {"actor_id": "a1", "canonical_name": "Alice"}
               for name in ("Alice", "masked woman")}
    projected = project_actor_roster(old, aliases)
    assert old[0] == {"identifier": "masked woman"}
    assert projected == [{"identifier": "Alice", "aliases": ["masked woman"]}, {"identifier": "Bob"}]
    by_id, alias_index = _character_lookup(projected)
    assert _resolve_character("masked woman", by_id, alias_index)[:3] == ("Alice", projected[0], "alias")
    assert _resolve_character("other woman", by_id, alias_index)[2] == "unregistered"
    attempts = []
    def protocol_retry(req):
        attempts.append(req)
        answer = {"groups": [{"canonical": "Alice", "aliases": ["masked woman"]}]} if len(attempts) == 1 else ref_response
        return SimpleNamespace(success=True, truncated=False, call_id=f"review-{len(attempts)}",
                               text=json.dumps(answer))
    monkeypatch.setattr(_text_gen, "create_service", lambda: SimpleNamespace(generate=protocol_retry))
    retry_budget = CallBudget(2)
    valid = review_actor_identities(plan, novel, budget=retry_budget)
    assert valid["review_call_id"] == "review-2" and retry_budget.total_model_calls == 2
    assert "上一份身份复核未通过" in attempts[1].user_prompt

    # Different IDs do not establish independent occurrences when one
    # coordinate range fully contains the other. The model sees coordinates.
    enclosing = next(ref for ref, row in catalog.items() if row["excerpt"] == novel)
    overlap = {"groups": [{**ref_response["groups"][0], "source_refs": [enclosing, refs[1]]}]}
    conflicts = identity_overlap_feedback(overlap, catalog)
    assert len(conflicts) == 1 and conflicts[0]["canonical"] == "Alice"
    assert conflicts[0]["overlapping_refs"] == [
        {"ref": enclosing, "span": [0, len(novel)]},
        {"ref": refs[1], "span": [catalog[refs[1]]["start"], catalog[refs[1]]["end"]]},
    ]
    assert refs in conflicts[0]["structural_only_unapproved_pairs"]
    original = copy.deepcopy(overlap)
    with pytest.raises(SpatialIrError, match="nonoverlapping source occurrences"):
        bind_identity_review_refs(overlap, call_id="overlap", plan=plan, novel_text=novel)
    assert overlap == original
    attempts.clear()

    def overlap_retry(req):
        attempts.append(req)
        answer = overlap if len(attempts) == 1 else ref_response
        return SimpleNamespace(success=True, truncated=False, call_id=f"overlap-{len(attempts)}",
                               text=json.dumps(answer))

    monkeypatch.setattr(_text_gen, "create_service", lambda: SimpleNamespace(generate=overlap_retry))
    valid = review_actor_identities(plan, novel, budget=CallBudget(2))
    assert valid["review_call_id"] == "overlap-2"
    assert '"span": [0, ' + str(len(novel)) + ']' in attempts[0].user_prompt
    assert "structural_only_unapproved_pairs" in attempts[1].user_prompt
    assert enclosing in attempts[1].user_prompt and refs[1] in attempts[1].user_prompt



def test_subject_gate_uses_only_unique_explicit_actor_alias_equivalence():
    from step01_script_gen.quality_issues import _character_roster_and_subject_issues
    script = {"characters": [{"identifier": "Alice", "aliases": ["masked woman"]},
                             {"identifier": "Bob"}],
              "shots": [{"index": 1, "main_subject": "Alice",
                         "frame_layouts": {"ff": [{"name": "masked woman"}], "lf": []}}]}
    assert not _character_roster_and_subject_issues(script)
    wrong = copy.deepcopy(script)
    wrong["shots"][0]["frame_layouts"]["ff"] = [{"name": "Bob"}]
    assert [i.code for i in _character_roster_and_subject_issues(wrong)] == ["frame_layout_subject_missing"]
    ambiguous = copy.deepcopy(script)
    ambiguous["characters"][1]["aliases"] = ["masked woman"]
    assert [i.code for i in _character_roster_and_subject_issues(ambiguous)] == ["frame_layout_subject_missing"]


def test_actor_identity_review_call_counter_matches_episode_child_contract():
    from step01_v2.production import CallBudget
    from step01_v2.episodes import _charge_child
    parent, child = CallBudget(4), CallBudget(3)
    parent.consume("actor_identity_review")
    child.consume("author")
    _charge_child(parent, None, {"run_id": "ep", "counts": child.counts}, "ep")
    assert parent.snapshot()["actor_identity_review_calls"] == 1
    assert parent.snapshot()["author_attempts"] == 1
    assert parent.total_model_calls == 2


def test_quote_context_witness_preserves_even_single_character_declared_voice():
    from step01_script_gen import lightweight_plan_two_stage as lpt
    novel = "“好”甲点头，尚未起身。"
    menu = {"@1": (1, 2), "@2": (3, len(novel))}
    req = {"id": "R1", "statement": novel[3:], "delivery": "spoken", "speaker": "甲",
           "source_id": "@1", "anchor_id": ""}
    draft = {"characters": ["甲"], "events": [{"id": "E1", "summary": "甲应答但尚未起身。", "kind": "推进"}],
             "facts": [{"id": "F1", "event_id": "E1", "claim": novel,
                        "source_ids": ["@1", "@2"], "requirements": [req]}], "fatal_victims": []}
    catalog = route.skeleton_selection_catalog(draft, menu, novel, CAP)
    risks = route.skeleton_refinement_risks(draft, catalog, novel, menu, CAP)
    witness = risks[0]["quote_context_witness"]
    assert witness["quote_text"] == "好" and witness["quote_ref"] == "@1"
    assert witness["outside_source_refs"] == ["@2"]
    prompt = lpt._carrier_refinement_prompt("risk", draft, risks, menu=menu, novel=novel, cap=CAP, budget=60)
    assert "原delivery及原speaker" in prompt and "不能填空或删除" in prompt
    spoken = {**req, "statement": "好"}
    outside = {**req, "id": "R1.s1", "delivery": "visual", "source_id": "@2", "speaker": ""}
    payload = {"replacements": [{"requirement_id": "R1", "parts": [spoken, outside]}],
               "kept_requirement_ids": []}
    refined, cat, _, lineage = route.apply_carrier_refinement(draft, payload, risks, menu, novel, CAP)
    assert lineage[0]["to_ids"] == ["R1", "R1.s1"]
    assert cat[0]["candidates"] and refined["facts"][0]["requirements"][1]["statement"] == req["statement"]
    for bad_parts in ([{**outside, "id": "R1"}], [{**spoken, "speaker": "乙"}, outside],
                      [{**spoken, "statement": ""}, outside]):
        with pytest.raises(route.VoiceCompileError):
            route.apply_carrier_refinement(draft, {"replacements": [{"requirement_id": "R1", "parts": bad_parts}],
                                                 "kept_requirement_ids": []}, risks, menu, novel, CAP)
    assert route._skeleton_quote_context_witness(req, {**draft["facts"][0], "source_ids": ["@1"]},
                                                catalog[0], novel, menu, CAP) is None


def test_camera_conflict_authorizes_only_exact_current_visual_movement_leaf():
    from tests.step01_v2._factories import fresh_director2
    from step01_v2.chapter import compile_chapter, _compile
    from step01_v2.repair import _allowed, _compute_projection_changed_shots
    from step01_script_gen.cross_field_checks import _camera_conflict_issues
    from shared.quality_gate import compute_script_revision

    ir, plan = fresh_director2()
    ir["shots"][0]["visual"]["camera_movement"] = "固定机位缓拉远"
    projection = compile_chapter(ir, plan)
    issue = _camera_conflict_issues(projection["shots"][0], 1)[0].to_dict()
    issue["source_revision"] = compute_script_revision(projection)
    assert issue["repair_targets"] == [{"shot_id": "1", "field_path": "camera_movement"}]
    def grants(row):
        return _allowed(ir, projection, [row], lambda: _compile(ir, plan), require_source_revision=True)
    allowed, insert, scopes, _, _ = grants(issue)
    assert allowed == {("shots", 0, "visual", "camera_movement")} and not insert and scopes
    for bad in ({**issue, "source_revision": "old"}, {**issue, "evidence": "wrong"},
                {**issue, "code": "some_other_issue"},
                {**issue, "repair_targets": [{"shot_id": "2", "field_path": "camera_movement"}]}):
        assert not grants(bad)[0]
    corrected = copy.deepcopy(ir)
    corrected["shots"][0]["visual"]["camera_movement"] = "缓慢拉远"
    result = compile_chapter(corrected, plan)
    assert not _camera_conflict_issues(result["shots"][0], 1)
    assert _compute_projection_changed_shots(projection, result) == [1]
    assert compute_script_revision(projection) != compute_script_revision(result)


def test_preaudit_exempts_only_explicit_nonphysical_depiction_not_person():
    from step01_v2.production import check_compiled_preaudit_readiness
    from step01_script_gen.quality_issues import has_physical_character_mention
    for text, blocked in (("甲画像定格在画轴上", False),
                          ("甲画像旁，甲本人走来", True),
                          ("甲站在画像前", True),
                          ("甲的倒影浮在水面", True),
                          ("甲剪影走过窗外", True)):
        script = {"shots": [{"index": 1, "duration_sec": 5, "ff_desc": text,
                             "frame_layouts": {"ff": [{"name": "甲", "on_screen": False}]}}]}
        findings = check_compiled_preaudit_readiness(script)
        assert bool([x for x in findings if x["code"] == "offscreen_character_name_leak"]) is blocked
        assert has_physical_character_mention(text, "甲") is blocked


def test_unregistered_visual_audit_feedback_is_physical_and_beat_bound():
    from step01_v2.visual_actor_obligations import missing_visual_actor_obligations, visual_actor_presence_issues
    from step01_v2.repair import _unregistered_positive_subject

    plan = {"shot_beats": ["匿名来客推门而入。", "匿名来客递交包裹后离开。"]}
    script = {"characters": [{"identifier": "店员"}],
              "shots": [{"index": 1, "ff_desc": "来客推门而入。", "plan_refs": {"beats": [1]},
                         "frame_layouts": {"ff": [{"name": "店员", "on_screen": True}]}},
                        {"index": 2, "lf_desc": "来客递交包裹后离开。", "plan_refs": {"beats": [2]},
                         "frame_layouts": {"lf": [{"name": "店员", "on_screen": True}]}}]}
    findings = [{"code": "model_audit_SUBJECT_MISSING_FROM_LAYOUT", "severity": "visual_risk",
                 "entity_id": "来客", "shot_id": n, "field_path": "frame_layouts.ff",
                 "evidence": "来客执行画内动作，布局缺失"} for n in (1, 2)]
    source = {"actors": [{"id": "clerk", "name": "店员"}]}
    assert _unregistered_positive_subject(source, script, findings[0])
    assert not _unregistered_positive_subject(source, script, {**findings[0], "entity_id": "店员"})
    obligations = missing_visual_actor_obligations(script, plan, findings)
    assert len(obligations) == 1 and obligations[0]["beat_refs"] == [1, 2]
    assert visual_actor_presence_issues(script, obligations)[0]["code"] == "required_visual_actor_unregistered"
    present = copy.deepcopy(script)
    present["characters"].append({"identifier": "来客"})
    present["shots"][0]["frame_layouts"]["ff"].append({"name": "来客", "on_screen": True})
    assert [i["code"] for i in visual_actor_presence_issues(present, obligations)] == ["required_visual_actor_absent"]
    present["shots"][1]["frame_layouts"]["lf"].append({"name": "来客", "on_screen": True})
    assert visual_actor_presence_issues(present, obligations) == []
    depiction = copy.deepcopy(script)
    depiction["shots"][0]["ff_desc"] = "来客画像挂于墙上。"
    depiction["shots"][1]["lf_desc"] = "来客肖像仍挂于墙上。"
    assert not missing_visual_actor_obligations(depiction, plan, findings)


def test_missing_positive_subject_denies_text_repair_even_in_mixed_shot():
    from tests.step01_v2._factories import fresh_director2
    from step01_v2.chapter import compile_chapter, _compile
    from step01_v2.repair import _allowed
    from shared.quality_gate import compute_script_revision
    ir, plan = fresh_director2()
    projection = compile_chapter(ir, plan)
    rev = compute_script_revision(projection)
    subject = {"code": "model_audit_SUBJECT_MISSING_FROM_LAYOUT", "severity": "visual_risk",
               "entity_id": "未登记来客", "shot_id": 1, "frame_id": "ff", "field_path": "frame_layouts.ff",
               "source_revision": rev, "evidence": "actual missing positive subject", "repairable": True,
               "repair_targets": [{"shot_id": 1, "field_path": "frame_layouts.ff"}]}
    text_issue = {**subject, "code": "offscreen_character_name_leak", "entity_id": "",
                  "field_path": "ff_desc", "repair_targets": [{"shot_id": 1, "field_path": "ff_desc"}]}
    assert not _allowed(ir, projection, [subject, text_issue], lambda: _compile(ir, plan),
                        require_source_revision=True)[0]
    known = {**subject, "entity_id": ir["actors"][0]["name"]}
    assert _allowed(ir, projection, [known], lambda: _compile(ir, plan),
                    require_source_revision=True)[0]


def test_chapter_capacity_prefreezes_real_simultaneous_occupants_without_formal_mapping():
    import hashlib
    from shared.plan_cache import plan_digest
    from step01_v2.chapter_capacity import bind_capacity_review, verify_capacity_proof, capacity_issues, vehicle_floor
    from step01_v2.compiler import SpatialIrError
    novel = "甲乙同坐小舟。丙跃上小舟，三人同船。"
    parent = {"lightweight_plan": {"novel_digest": hashlib.sha256(novel.encode()).hexdigest()},
              "voice_contract": {"lock": {"facts": [{"uid": "F1", "sources": [{"start": 0, "end": len(novel)}]}]}}}
    schedule = {"episode_count": 2, "v2": {"plan": parent, "plan_sha256": plan_digest(parent)}}
    row = {"asset_name": "小舟", "peak_actor_labels": ["甲", "乙", "丙"],
           "episode_indices": [1, 2], "source_refs": ["F1.e1"]}
    contract = bind_capacity_review({"vehicles": [row]}, schedule, novel, call_id="independent")
    assert verify_capacity_proof(contract, schedule, novel) == contract
    assert (contract["vehicles"][0]["min_major_m"], contract["vehicles"][0]["min_minor_m"]) == (3.2, 1.4)
    assert vehicle_floor(2) == (2.6, 1.4)
    def skeleton(length, width, name="小舟"):
        return {"scene_objects": [{"id": "b", "name": name, "length_m": length, "width_m": width}],
                "spaces": [{"id": "boat", "kind": "vehicle", "scene_object": "b"}]}
    assert capacity_issues(skeleton(3.0, 1.5), contract["vehicles"], 1)[0]["code"] == "CHAPTER_VEHICLE_CAPACITY_CONFLICT"
    assert capacity_issues(skeleton(5.0, 1.3), contract["vehicles"], 2)[0]["code"] == "CHAPTER_VEHICLE_CAPACITY_CONFLICT"
    assert not capacity_issues(skeleton(3.2, 1.5), contract["vehicles"], 1)
    assert capacity_issues(skeleton(5, 2, "采莲小舟"), contract["vehicles"], 1)[0]["code"] == "CHAPTER_VEHICLE_UNBOUND"
    aliases = {"groups": [{"canonical": "甲", "aliases": ["乙"]}]}
    with pytest.raises(SpatialIrError):
        bind_capacity_review({"vehicles": [row]}, schedule, novel, call_id="invalid", actor_proof=aliases)
    bad = copy.deepcopy(contract); bad["vehicles"][0]["min_major_m"] = 3
    with pytest.raises(SpatialIrError):
        verify_capacity_proof(bad, schedule, novel)


def test_boundary_speaker_resolves_approved_inherited_actor_alias_not_a_second_actor(monkeypatch):
    import hashlib
    from shared.plan_cache import plan_digest
    from step01_v2 import author_skeleton
    from step01_v2.actor_identity import SCHEMA

    novel = "The masked woman lifted her mask. Her name was Alice."
    voice = {"stage1": {"characters": ["Alice", "masked woman"]},
             "lock": {"source_revision": hashlib.sha256(novel.encode()).hexdigest(),
                      "facts": [{"uid": "F1", "sources": [{"start": 0, "end": len(novel)}]}]}}
    plan = {"voice_contract": voice, "lightweight_plan": {"route": "two_stage_v2",
            "voice_lock_sha256": plan_digest(voice)}, "shot_beats": [{}]}
    body = {"schema": SCHEMA, "source_sha256": voice["lock"]["source_revision"],
            "voice_lock_sha256": plan_digest(voice), "review_call_id": "independent-1",
            "groups": [{"canonical": "Alice", "aliases": ["masked woman"], "evidence": [
                {"fact_id": "F1", "start": 4, "end": 16, "excerpt": novel[4:16]},
                {"fact_id": "F1", "start": 46, "end": 51, "excerpt": novel[46:51]},
            ]}]}
    proof = {**body, "proof_sha256": plan_digest(body)}
    monkeypatch.setattr(author_skeleton, "authoring_voice_index", lambda _: [
        {"id": "D1", "delivery": "spoken", "speaker_name": "Alice", "beats": [1]}])
    skeleton = {"scene_objects": [], "spaces": [{"id": "room", "kind": "area",
                "regions": [{"id": "center"}]}], "actors": [{"id": "a_old", "name": "masked woman"}],
                "props": [], "initial": {"actors": {"a_old": {"space_id": "room", "region_id": "center"}}, "props": {}},
                "shots": [{"shot_index": 0, "duration_ms": 5000, "timeline": "present", "beat_refs": [1],
                           "primary_space_id": "room", "speech": [{"voice_ref": "D1", "start_ms": 0, "end_ms": 1000,
                               "speaker_visibility": "on_screen", "mouth_visibility": "visible", "sync_requirement": "precise"}],
                           "mouth_blocks": []}], "actor_identity_contract": proof}
    def boundary_issues(candidate):
        return [e for e in author_skeleton.validate_author_skeleton(candidate, plan)
                if e.get("code") == "SPEAKER_VISIBILITY_CONFLICT"]
    assert not boundary_issues(skeleton)
    absent = copy.deepcopy(skeleton)
    absent["initial"]["actors"]["a_old"] = {"state": "absent"}
    assert boundary_issues(absent)
    unproven = copy.deepcopy(skeleton)
    unproven.pop("actor_identity_contract")
    assert boundary_issues(unproven)
    duplicate = copy.deepcopy(skeleton)
    duplicate["actors"].append({"id": "a_new", "name": "Alice"})
    assert any(e["code"] == "DUPLICATE_ACTOR_IDENTITY" for e in author_skeleton.validate_author_skeleton(duplicate, plan))


def test_unquoted_standalone_exclamation_rebind_preserves_exact_audible_text():
    novel = "众人抬头。\n\n天哪！\n\n门外有人。"
    start = novel.index("天哪")
    menu = {"@1": (start, start + len("天哪！"))}
    req = {"id": "R1", "statement": "天哪！", "delivery": "spoken", "speaker": "甲", "source_id": "@1", "anchor_id": ""}
    draft = {"characters": ["甲"], "events": [{"id": "E1", "summary": "众人震惊", "kind": "推进"}],
             "facts": [{"id": "F1", "event_id": "E1", "claim": "天哪！", "source_ids": ["@1"], "requirements": [req]}], "fatal_victims": []}
    catalog = route.skeleton_selection_catalog(draft, menu, novel, CAP)
    risks = route.skeleton_refinement_risks(draft, catalog, novel, menu, CAP)
    assert not catalog[0]["candidates"] and risks[0]["unquoted_voice_witness"]["text"] == req["statement"]
    part = {**req, "delivery": "narration", "speaker": "", "statement": ""}
    payload = {"replacements": [{"requirement_id": "R1", "parts": [part]}], "kept_requirement_ids": []}
    fixed, fixed_cat, _, lineage = route.apply_carrier_refinement(draft, payload, risks, menu, novel, CAP, 680)
    assert fixed["facts"][0]["requirements"][0] == {**part, "statement": req["statement"]}
    assert fixed_cat[0]["candidates"] and lineage[0]["op"] == "replace"
    for bad in ({**part, "delivery": "visual"}, {**part, "statement": "天啊！"}, {**part, "speaker": "乙"}):
        with pytest.raises(route.VoiceCompileError, match="voice_identity"):
            route.apply_carrier_refinement(draft, {**payload, "replacements": [{"requirement_id": "R1", "parts": [bad]}]}, risks, menu, novel, CAP)
    direct_quote = "甲说：‘天哪！’"
    qstart = direct_quote.index("天哪")
    qmenu = {"@1": (qstart, qstart + 3)}
    forged_risk = [{**risks[0], "unquoted_voice_witness": risks[0]["unquoted_voice_witness"]}]
    with pytest.raises(route.VoiceCompileError, match="voice_identity"):
        route.apply_carrier_refinement(draft, payload, forged_risk, qmenu, direct_quote, CAP)


def test_prior_chapter_roster_adds_only_names_witnessed_in_selected_current_facts():
    novel = "甲走进客栈。乙掌柜迎出来。丙在别处。"
    menu = {"@1": (0, len("甲走进客栈。")), "@2": (len("甲走进客栈。"), len("甲走进客栈。乙掌柜迎出来。")),
            "@3": (len("甲走进客栈。乙掌柜迎出来。"), len(novel))}
    candidate = {"characters": ["甲", "乙掌柜", "丙", "丁"],
                 "facts": [{"id": "F1", "source_ids": ["@1", "@2"]}]}
    notes = route.source_grounded_chapter_roster_additions(candidate, ["甲"], menu, novel)
    assert [r["name"] for r in notes] == ["乙掌柜"]
    assert notes[0]["evidence"] == [{"fact_id": "F1", "source_id": "@2"}]
    assert candidate["characters"] == ["甲", "乙掌柜", "丙", "丁"]
    from step01_script_gen.lightweight_plan_two_stage import _roster_block
    assert "不是本章完整名单" in _roster_block(["甲"], {}, prior_partial=True)
    assert "不是本章完整名单" not in _roster_block(["甲"], {})


def test_unreferenced_source_only_roster_pruning_preserves_unknown_and_used_names():
    novel = "甲进门。乙掌柜迎接。旁人谈及丙和戊。"
    menu = {"@1": (0, len("甲进门。乙掌柜迎接。")), "@2": (len("甲进门。乙掌柜迎接。"), len(novel))}
    candidate = {"characters": ["甲", "乙掌柜", "丙", "丁", "戊"],
                 "facts": [{"id": "F1", "source_ids": ["@1"], "requirements": []}],
                 "events": [{"id": "E1", "summary": "戊在远处等候"}], "fatal_victims": []}
    before = copy.deepcopy(candidate)
    keep = ["甲", "乙掌柜"]  # canonical plus source-grounded selected name
    normalized, notes = route.prune_unreferenced_chapter_roster(candidate, keep, menu, novel)
    assert normalized["characters"] == ["甲", "乙掌柜", "丁", "戊"]
    assert [x["name"] for x in notes] == ["丙"]
    assert candidate == before and {k: v for k, v in normalized.items() if k != "characters"} == {k: v for k, v in before.items() if k != "characters"}
    selected = copy.deepcopy(candidate)
    selected["facts"][0]["source_ids"].append("@2")
    assert not route.prune_unreferenced_chapter_roster(selected, keep, menu, novel)[1]


def test_source_selection_rejects_unknown_and_recovers_only_declared_ineligible_narration(monkeypatch):
    novel, menu, skel = _sibling_fixture(monkeypatch)
    monkeypatch.delenv("STEP01_PLANB_CONTINUOUS_NARRATION", raising=False)
    skel["facts"][0]["source_ids"].append("@1")
    skel["facts"][0]["requirements"][0]["source_id"] = "@1"
    cat = route.skeleton_selection_catalog(skel, menu, novel, CAP)
    assert "@1" not in {p[0] for p in cat[0]["candidates"]}
    selection = {"selections": [{"requirement_id": "R1", "source_id": "@1", "anchor_id": ""},
                                {"requirement_id": "R2", "source_id": "@1.2", "anchor_id": ""},
                                {"requirement_id": "R3", "source_id": "@3", "anchor_id": "@3"}]}
    with pytest.raises(route.VoiceCompileError, match="source_selection_invalid"):
        route.apply_skeleton_source_selection(skel, selection, cat, menu)
    fixed, notes = route.apply_or_repair_skeleton_source_selection(skel, selection, cat, menu, novel, CAP, 100)
    assert notes and all(n["semantic_approval"] is False for n in notes)
    assert not route.diagnose_stage1(fixed, novel, menu, CAP, 100)["problems"]
    assert fixed["facts"][1] == skel["facts"][1]
    assert "R1" in route.source_reselection_review_ids(fixed, {n["requirement_id"] for n in notes})
    for invalid in ("missing-ref", "@3"):
        bad = copy.deepcopy(selection); bad["selections"][0]["source_id"] = invalid
        with pytest.raises(route.VoiceCompileError, match="source_selection_invalid"):
            route.apply_or_repair_skeleton_source_selection(skel, bad, cat, menu, novel, CAP, 100)
    duplicate = copy.deepcopy(selection); duplicate["selections"].append(duplicate["selections"][0])
    with pytest.raises(route.VoiceCompileError):
        route.apply_or_repair_skeleton_source_selection(skel, duplicate, cat, menu, novel, CAP, 100)


def test_attributed_voice_witnesses_are_typed_exact_and_opt_in(monkeypatch):
    from step01_script_gen import plan_voice_compiler as compiler

    monkeypatch.setenv("STEP01_ROUTE_A_PLANB_CROSS_SHOT", "1")
    monkeypatch.setenv("LIGHTWEIGHT_PLAN_SEMANTIC_REVIEW", "1")
    spoken = "“请将钥匙还给我。还要核对账目。\n\n说到这儿，掌柜忽然停下了脚步。"
    said = compiler.Span(1, spoken.index("。") + 1)
    thought = "小吏知道自己误会了同伴。\n\n那么，我该怎样解释呢？\n\n他向来信任我，我不能让他失望。"
    line = "那么，我该怎样解释呢？"
    a = thought.index(line)
    mental = compiler.Span(a, a + len(line))
    assert compiler.exceptional_voice_witness(spoken, said, "spoken", "掌柜") is None
    monkeypatch.setenv("STEP01_PLANB_ATTRIBUTED_VOICE", "1")
    spoken_witness = compiler.exceptional_voice_witness(spoken, said, "spoken", "掌柜")
    assert spoken_witness and spoken_witness.kind == "attributed_unclosed_quote"
    assert spoken[spoken_witness.context.start:spoken_witness.context.end].startswith("说到这儿，掌柜")
    thought_witness = compiler.exceptional_voice_witness(thought, mental, "inner_monologue", "小吏")
    assert thought_witness and thought_witness.kind == "attributed_direct_thought"
    assert thought_witness.attribution == "小吏知道"
    assert not list(compiler.quoted_inner_spans(spoken))  # never ordinary quote authority
    assert not list(compiler.quoted_inner_spans(thought))
    assert compiler.exceptional_voice_witness(spoken, said, "spoken", "掌") is None
    assert compiler.exceptional_voice_witness(spoken, said, "spoken", "别人") is None
    assert compiler.exceptional_voice_witness(spoken, said, "inner_monologue", "掌柜") is None
    assert compiler.exceptional_voice_witness(spoken, compiler.Span(0, said.end), "spoken", "掌柜") is None
    assert compiler.exceptional_voice_witness(spoken, compiler.Span(said.start, len(spoken)), "spoken", "掌柜") is None
    assert compiler.exceptional_voice_witness(spoken.replace("说到这儿，掌柜忽然", "说到这儿，掌柜听完"),
                                              said, "spoken", "掌柜") is None
    assert compiler.exceptional_voice_witness(spoken.replace("说到这儿，掌柜忽然", "次日，掌柜忽然"),
                                              said, "spoken", "掌柜") is None
    assert compiler.exceptional_voice_witness(thought, mental, "spoken", "小吏") is None
    assert compiler.exceptional_voice_witness(thought, compiler.Span(a + 3, mental.end), "inner_monologue", "小吏") is None
    assert compiler.exceptional_voice_witness(thought, mental, "inner_monologue", "同伴") is None
    assert compiler.exceptional_voice_witness(thought.replace("他向来信任我", "书信写道我很信任他"), mental,
                                              "inner_monologue", "小吏") is None
    monkeypatch.setenv("LIGHTWEIGHT_PLAN_SEMANTIC_REVIEW", "0")
    assert compiler.exceptional_voice_witness(thought, mental, "inner_monologue", "小吏") is None


def test_explicit_retrospective_thought_requires_exact_named_adjacent_attribution(monkeypatch):
    from step01_script_gen import plan_voice_compiler as compiler

    monkeypatch.setenv("STEP01_ROUTE_A_PLANB_CROSS_SHOT", "1")
    monkeypatch.setenv("STEP01_PLANB_ATTRIBUTED_VOICE", "1")
    monkeypatch.setenv("LIGHTWEIGHT_PLAN_SEMANTIC_REVIEW", "1")
    thought = "眼下别无选择。既然如此，何不回城呢？\n\n这是小吏想到的，能脱困的唯一办法。"
    question = "既然如此，何不回城呢？"
    start = thought.index(question)
    span = compiler.Span(start, start + len(question))
    witness = compiler.exceptional_voice_witness(thought, span, "inner_monologue", "小吏")
    assert witness and witness.kind == "attributed_retrospective_thought"
    assert witness.body == span and witness.attribution == "这是小吏想到的"
    assert question in thought[witness.context.start:witness.context.end]
    assert compiler.exceptional_voice_witness(thought, span, "spoken", "小吏") is None
    assert compiler.exceptional_voice_witness(thought, span, "inner_monologue", "小") is None
    assert compiler.exceptional_voice_witness(thought, compiler.Span(start + 1, span.end), "inner_monologue", "小吏") is None
    for wrong in (thought.replace("这是小吏想到的", "这是同伴想到的"),
                  thought.replace("这是小吏想到的，", "这是小吏想到的旧事，"),
                  thought.replace("眼下别无选择", "小吏开口说话"),
                  thought.replace("这是小吏想到的", "这是小吏提起的")):
        begin = wrong.index(question)
        assert compiler.exceptional_voice_witness(wrong, compiler.Span(begin, begin + len(question)),
                                                  "inner_monologue", "小吏") is None
    monkeypatch.setenv("LIGHTWEIGHT_PLAN_SEMANTIC_REVIEW", "0")
    assert compiler.exceptional_voice_witness(thought, span, "inner_monologue", "小吏") is None


@pytest.mark.parametrize("scheduler", ["main", "legacy"])
def test_attributed_voice_requires_review_and_bound_exact_replay(monkeypatch, scheduler):
    from step01_script_gen import lightweight_plan_two_stage as lpt
    from shared.plan_cache import plan_digest
    from tests.step01_script_gen.test_route_a_v2_five_run_batch3_feedback_and_e2e import _build_stage2_with_visuals_and_fatal

    monkeypatch.setenv(lpt.TWO_STAGE_ENV, "1")
    monkeypatch.setenv(route.ENV, "1")
    monkeypatch.delenv("EPISODE_SPLIT_ENABLED", raising=False)
    monkeypatch.setattr("step01_script_gen.outline.round_archive_writer", lambda *args, **kwargs: None)
    monkeypatch.setenv("STEP01_ROUTE_A_PLANB_CROSS_SHOT", "1")
    monkeypatch.setenv("STEP01_PLANB_CONTINUOUS_NARRATION", "1")
    monkeypatch.setenv("STEP01_PLANB_CARRIER_SKELETON", "1")
    monkeypatch.setenv("STEP01_PLANB_ATTRIBUTED_VOICE", "1")
    monkeypatch.setenv("LIGHTWEIGHT_PLAN_SEMANTIC_REVIEW", "1")
    novel = ("看客围着柜台。\n\n“请将钥匙还给我。还要核对账目。\n\n说到这儿，掌柜忽然停下了脚步。"
             "\n\n小吏知道自己误会了同伴。\n\n那么，我该怎样解释呢？\n\n他向来信任我，我不能让他失望。")
    _, menu = lpt._source_menu(novel, CAP)
    refs = {novel[a:b]: r for r, (a, b) in menu.items()}

    def req(rid, text, delivery, speaker):
        return dict(id=rid, statement=text, delivery=delivery, speaker=speaker, source_id=refs[text], anchor_id="")

    reqs = [req("R1", "看客围着柜台。", "visual", ""),
            req("R2", "请将钥匙还给我。", "spoken", "掌柜"),
            req("R3", "还要核对账目。", "spoken", "掌柜"),
            req("R4", "那么，我该怎样解释呢？", "inner_monologue", "小吏")]
    draft = dict(characters=["掌柜", "小吏"], events=[dict(id="E1", summary="核对账目", kind="推进")],
                 fatal_victims=[], facts=[dict(id="F1", event_id="E1", claim="核对账目并自问原因",
                                               source_ids=[q["source_id"] for q in reqs], requirements=reqs)])
    catalog = route.skeleton_selection_catalog(draft, menu, novel, CAP)
    assert all(row["candidates"] for row in catalog)
    prep = route.prepare(draft, novel, menu, CAP, 680)
    assert [u.text for u in prep.lock.units] == [q["statement"] for q in reqs[1:]]
    assert len(prep.snapshot["attributed_voice_evidence"]) == 3
    packet = route.semantic_review_packet(prep, novel)
    checks = packet["spoken_checks"]
    assert set(checks) == {"R2", "R3", "R4"}
    assert checks["R4"][0]["attribution_witness"]["kind"] == "attributed_direct_thought"
    assert "逐字写出 attribution" in route.semantic_review_output_footer(packet)
    with pytest.raises(route.VoiceCompileError, match="attributed_voice_review_missing"):
        route.attach({}, draft, {}, prep, CAP, 680)
    proofs = [dict(requirement_id=rid, voice_id=rows[0]["voice_id"], voice_excerpt=rows[0]["text"],
                   explanation=rows[0]["attribution_witness"]["attribution"] +
                   ("明确属于该人物直接内心话" if rid == "R4" else "明确为该人物发声原话"))
              for rid, rows in checks.items()]
    payload = {"findings": [], "narration_proofs": [], "spoken_proofs": proofs}
    outcome = route.evaluate_semantic_review_payload(payload, prep, novel_text=novel)
    assert outcome["is_legal_empty"], outcome
    wrong = {**payload, "spoken_proofs": [{**p, "explanation": "原文一致"} for p in proofs]}
    assert not route.evaluate_semantic_review_payload(wrong, prep, novel_text=novel)["is_legal_empty"]
    with pytest.raises(route.VoiceCompileError, match="attributed_voice_review_invalid"):
        route.bind_attributed_review(prep, novel, wrong)
    approved = route.bind_attributed_review(prep, novel, payload)
    plan = dict(lightweight_plan={}, voice_units=[dict(unit_uid=uid) for uid in ("d01", "d02", "n01")],
                narration_lines=[{}], speech={"voices": {"N1": {}}})
    route.attach(plan, draft, {}, approved, CAP, 680)
    assert len(plan["voice_contract"]["attributed_voice_proofs"]) == 3
    # Even if a caller recalculates the contract digest, deleting or weakening
    # this exceptional proof must be detected before stage2 readback.
    del plan["voice_contract"]["attributed_voice_proofs"]
    plan["lightweight_plan"]["voice_lock_sha256"] = plan_digest(plan["voice_contract"])
    with pytest.raises(route.VoiceCompileError, match="attributed_voice_review_missing"):
        route.verify(plan, {}, novel, menu)
    selection = {"selections": [{"requirement_id": q["id"], "source_id": q["source_id"], "anchor_id": ""}
                                for q in reqs if q["delivery"] != "visual"]}
    stage2 = _build_stage2_with_visuals_and_fatal(prep, menu)
    svc = _StubSvc([draft, selection, stage2])
    result = _run_scheduler(scheduler, novel, svc, budget_max=100, semantic_reviewer=lambda _packet: payload)
    assert result["executable"], result.get("failure")
    assert svc.schemas == ["voice_lock_carrier_skeleton", "voice_lock_source_selection", "voice_lock_beats"]
    assert len(result["plan"]["voice_contract"]["attributed_voice_proofs"]) == 3
    monkeypatch.setenv("STEP01_PLANB_ATTRIBUTED_VOICE", "0")
    # A locked exceptional candidate cannot be accepted via the legacy path.
    assert route.diagnose_stage1(draft, novel, menu, CAP, 680)["problems"]


def test_embedded_quoted_term_continuous_narration_needs_semantic_review(monkeypatch):
    from step01_script_gen import lightweight_plan_two_stage as lpt, plan_voice_compiler as comp

    monkeypatch.setenv("STEP01_ROUTE_A_PLANB_CROSS_SHOT", "1")
    monkeypatch.setenv("STEP01_PLANB_CONTINUOUS_NARRATION", "1")
    monkeypatch.setenv("LIGHTWEIGHT_PLAN_SEMANTIC_REVIEW", "1")
    narrative = ("前日主管因账册出了问题，衙门把这次核验的经过一一告知街坊，众人唯恐有人被“误认”，"
                 "因此此后每次出门都要仔细核对身份，免得无辜人员受到牵连。")
    novel = narrative + "主管说：“已经核查。”"
    span = comp.Span(0, len(narrative))
    assert comp.plan_continuous_narration_spans(novel, span, cap=CAP) is None
    monkeypatch.setenv("STEP01_PLANB_ATTRIBUTED_VOICE", "1")
    witnesses = comp.embedded_narration_term_witnesses(novel, span)
    assert len(witnesses) == 1 and witnesses[0].attribution == '被“误认”'
    cuts = comp.plan_continuous_narration_spans(novel, span, cap=CAP)
    assert cuts and len(cuts) == 2
    assert "".join(narrative[a:b] for a, b in cuts) == narrative
    negative = narrative.replace('被“误认”', '问道“误认”')
    assert not comp.embedded_narration_term_witnesses(negative, comp.Span(0, len(negative)))
    assert comp.plan_continuous_narration_spans(negative, comp.Span(0, len(negative)), cap=CAP) is None
    _, menu = lpt._source_menu(novel, CAP)
    refs = {novel[a:b]: r for r, (a, b) in menu.items()}
    assert narrative in refs
    rs = [dict(id="R1", statement=narrative, delivery="narration", speaker="", source_id=refs[narrative], anchor_id=""),
          dict(id="R2", statement="已经核查。", delivery="spoken", speaker="主管", source_id=refs["已经核查。"], anchor_id="")]
    draft = dict(characters=["主管"], events=[dict(id="E1", summary="核查", kind="推进")], fatal_victims=[],
                 facts=[dict(id="F1", event_id="E1", claim="说明核查原因和结果", source_ids=[q["source_id"] for q in rs], requirements=rs)])
    prepared = route.prepare(draft, novel, menu, CAP, 100)
    assert prepared.lock.units[0].cross_shot_spans == cuts
    packet = route.semantic_review_packet(prepared, novel)
    assert packet["narration_checks"]["R1"][0]["attribution_witnesses"][0]["kind"] == "embedded_narration_term"
    assert "非对白性质" in route.semantic_review_output_footer(packet)
    proof = dict(requirement_id="R1", voice_id="V1", voice_excerpt=narrative,
                 explanation='被“误认”是叙述中的短术语，不是人物发声')
    spoken = dict(requirement_id="R2", voice_id="V2", voice_excerpt="已经核查。", explanation="原话完整")
    payload = dict(findings=[], narration_proofs=[proof], spoken_proofs=[spoken])
    outcome = route.evaluate_semantic_review_payload(payload, prepared, novel_text=novel)
    assert outcome["is_legal_empty"], outcome
    assert route.bind_attributed_review(prepared, novel, payload).attributed_voice_proofs[0]["proof_group"] == "narration_proofs"
    assert not route.evaluate_semantic_review_payload({**payload, "narration_proofs": [{**proof, "explanation": "整体无误"}]}, prepared, novel_text=novel)["is_legal_empty"]
    with pytest.raises(route.VoiceCompileError, match="attributed_voice_review_missing"):
        route.attach({}, draft, {}, prepared, CAP, 100)


def test_closed_quote_split_cost_matches_real_episode_windows_and_version(monkeypatch):
    from step01_script_gen import lightweight_plan_two_stage as lpt, plan_voice_compiler as comp
    from step01_script_gen.episode_split import split_speech_need_ms

    monkeypatch.setenv("STEP01_ROUTE_A_PLANB_CROSS_SHOT", "1")
    quote = ("你先把库房里头各箱的货物逐件核对清楚，抄下每一张凭据和值班人的姓名，"
             "再把登记册和封条编号交给主管逐项复查，切记不要随便改动任何记录。")
    novel = "主管说道：“" + quote + "”"
    _, menu = lpt._source_menu(novel, CAP)
    ref = next(k for k, (a, b) in menu.items() if novel[a:b] == quote)
    draft = dict(characters=["主管"], events=[dict(id="E1", summary="核对货物", kind="推进")], fatal_victims=[],
                 facts=[dict(id="F1", event_id="E1", claim="主管要求核对全部纪录", source_ids=[ref],
                             requirements=[dict(id="R1", statement=quote, delivery="spoken", speaker="主管",
                                                source_id=ref, anchor_id="")])])
    monkeypatch.delenv("STEP01_PLANB_EXACT_SPLIT_COST", raising=False)
    old = route.prepare(draft, novel, menu, CAP, 100)
    unit = old.lock.units[0]
    assert unit.cross_shot_spans
    expected = split_speech_need_ms(unit.text[a:b] for a, b in unit.cross_shot_spans) / 1000
    assert expected > old.lock.total_sec + 0.1
    assert "voice_cost_basis" not in old.snapshot
    monkeypatch.setenv("STEP01_PLANB_EXACT_SPLIT_COST", "1")
    corrected = route.prepare(draft, novel, menu, CAP, 100)
    assert corrected.lock.total_sec == expected == corrected.lock.units[0].duration_sec
    assert corrected.snapshot["voice_cost_basis"] == comp.VOICE_COST_SPLIT_WINDOW
    assert corrected.lock.units[0].unit_uid == unit.unit_uid
    assert route._voice_mechanical_cost(novel, unit.span, "spoken", CAP) == expected
    bound = (old.lock.total_sec + corrected.lock.total_sec) / 2
    assert route.diagnose_stage1(draft, novel, menu, CAP, bound)["problems"]
    with comp.voice_cost_basis_override(False):
        assert route.prepare(draft, novel, menu, CAP, 100).snapshot == old.snapshot
        assert not route.diagnose_stage1(draft, novel, menu, CAP, bound)["problems"]
    assert route.prepare(draft, novel, menu, CAP, 100).snapshot == corrected.snapshot


def test_prior_reviewed_fatal_source_bridge_is_same_revision_and_fact_only(monkeypatch):
    import hashlib
    from step01_script_gen import lightweight_plan_two_stage as lpt

    novel = "守卫打开箱子，发现里边的人已死。旁人认出死者。"
    _, menu = lpt._source_menu(novel, CAP)
    refs = {novel[a:b]: r for r, (a, b) in menu.items()}
    first, second = refs["守卫打开箱子，发现里边的人已死。"], refs["旁人认出死者。"]
    skeleton = dict(characters=["守卫"], events=[dict(id="E1", summary="发现死者", kind="推进")],
                    fatal_victims=[dict(name="死者", event_id="E1", evidence_id="F1", flashback_evidence_id="")],
                    facts=[dict(id="F1", event_id="E1", claim="发现死者", source_ids=[first, second],
                                requirements=[dict(id="R1", statement="守卫打开箱子", delivery="visual",
                                                   speaker="", source_id=first, anchor_id="")])])
    record = dict(name="死者", event_id="E1", evidence_id=first, flashback_evidence_id=second)
    packet = {"source_sha256": hashlib.sha256(novel.encode()).hexdigest(), "review_call_id": "prior-reviewed",
              "records": [record]}
    feedback = [{"prior_reviewed_fatal_evidence": packet}]
    assert route.prior_reviewed_fatal_sources(feedback, novel) == packet
    assert route.prior_reviewed_fatal_sources(feedback, novel + "新") is None
    with pytest.raises(route.VoiceCompileError, match="evidence_id"):
        route.skeleton_close_declared_evidence(skeleton, menu)
    fixed, notes = route.skeleton_close_declared_evidence(skeleton, menu, prior_fatal_sources=packet)
    assert fixed["fatal_victims"] == [record]
    assert notes[-1]["semantic_approval"] is False and notes[-1]["prior_review_call_id"] == "prior-reviewed"
    assert fixed["facts"] == skeleton["facts"] and fixed["events"] == skeleton["events"]
    for bad in ({**packet, "records": [{**record, "name": "别人"}]},
                {**packet, "records": [{**record, "event_id": "E2"}]},
                {**packet, "records": [{**record, "evidence_id": "@unknown"}]},
                {**packet, "records": [record, record]}):
        with pytest.raises(route.VoiceCompileError, match="evidence_id"):
            route.skeleton_close_declared_evidence(skeleton, menu, prior_fatal_sources=bad)
    wrong_fact = copy.deepcopy(skeleton)
    wrong_fact["fatal_victims"][0]["evidence_id"] = "F99"
    with pytest.raises(route.VoiceCompileError, match="evidence_id"):
        route.skeleton_close_declared_evidence(wrong_fact, menu, prior_fatal_sources=packet)


def test_stage2_independent_visual_source_nearby_ordinary_voice_only(monkeypatch):
    from step01_script_gen import lightweight_plan_two_stage as lpt

    monkeypatch.setenv("STEP01_ROUTE_A_PLANB_CROSS_SHOT", "1")
    monkeypatch.setenv("STEP01_PLANB_CONTINUOUS_NARRATION", "1")
    monkeypatch.setenv("STEP01_PLANB_EXACT_SPLIT_COST", "1")
    novel = "叙述说明来访需要登记。隔了一句必要的过渡。守卫拿起木牌。告示牌立在门前。守卫说：“请登记。”"
    _, menu = lpt._source_menu(novel, CAP)
    refs = {novel[a:b]: r for r, (a, b) in menu.items()}
    def req(rid, text, delivery, speaker=""):
        return dict(id=rid, statement=text, delivery=delivery, speaker=speaker, source_id=refs[text], anchor_id="")
    a = [req("R1", "叙述说明来访需要登记。", "narration"), req("R2", "守卫拿起木牌。", "visual"),
         req("R3", "请登记。", "spoken", "守卫")]
    b = [req("R4", "告示牌立在门前。", "visual")]
    draft = dict(characters=["守卫"], events=[dict(id="E1", summary="登记", kind="推进")], fatal_victims=[],
                 facts=[dict(id="F1", event_id="E1", claim="登记", source_ids=[q["source_id"] for q in a], requirements=a),
                        dict(id="F2", event_id="E1", claim="告示", source_ids=[q["source_id"] for q in b], requirements=b)])
    prep = route.prepare(draft, novel, menu, CAP, 100)
    catalog = route.stage2_visual_mount_catalog(prep, menu, novel, 100)
    mounts = {r["visual_id"]: r["compatible_voice_mounts"] for r in catalog["co_mount_suggestions"]}
    assert any(v["voice_id"] == "V1" and v["source_basis"] == "independent_visual_source_same_fact"
               and v["source_id"] == refs["守卫拿起木牌。"] for v in mounts["R2"])
    assert not any(v["source_basis"] == "independent_visual_source_same_fact" for v in mounts.get("R4", []))
    stage2 = dict(unsupported_fact_ids=[], end_hook="", hook_voice_ids=[], shot_beats=[
        dict(event_id="E1", text="守卫拿起木牌。", purpose="登记", source_id=refs["守卫拿起木牌。"],
             voice_id="V1", visual_ids=["R2"], fatal_victims=[]),
        dict(event_id="E1", text="告示牌立在门前。", purpose="告示", source_id=refs["告示牌立在门前。"],
             voice_id="", visual_ids=["R4"], fatal_victims=[]),
        dict(event_id="E1", text="守卫开口。", purpose="登记", source_id=refs["请登记。"],
             voice_id="V2", visual_ids=[], fatal_victims=[]),
    ])
    fill = route.bind(stage2, prep, menu, novel)
    assert fill["narration_lines"][0]["text"] == "叙述说明来访需要登记。"
    assert fill["dialogue_lines"] == ["请登记。"]
    monkeypatch.setenv("STEP01_PLANB_EXACT_SPLIT_COST", "0")
    legacy = route.stage2_visual_mount_catalog(prep, menu, novel, 100)
    assert not any(v["source_basis"] == "independent_visual_source_same_fact"
                   for r in legacy["co_mount_suggestions"] for v in r["compatible_voice_mounts"])


def test_exact_voice_mount_floor_is_hard_only_for_complete_lock(monkeypatch):
    from step01_script_gen.episode_split import diagnose_stage1_episode_pressure

    monkeypatch.setenv("STEP01_ROUTE_A_PLANB_CROSS_SHOT", "1")
    cfg = {"hard_max_sec": 15, "max_count": 4}
    metric = dict(units=[dict(duration_sec=14.9, event_id="E1", delivery="spoken")] * 4,
                  complete_obligations=True, failed_groups=[])
    assert not diagnose_stage1_episode_pressure({}, metric, cfg)["hard_reject"]
    monkeypatch.setenv("STEP01_PLANB_EXACT_SPLIT_COST", "1")
    pressure = diagnose_stage1_episode_pressure({}, metric, cfg)
    assert pressure["hard_reject"] and pressure["mandatory_voice_mount_floor_proven"]
    assert pressure["mandatory_voice_mount_floor_sec"] == 61.6 and pressure["chapter_capacity_sec"] == 60
    assert not diagnose_stage1_episode_pressure({}, {**metric, "complete_obligations": False}, cfg)["hard_reject"]
    assert not diagnose_stage1_episode_pressure({}, {**metric, "units": [dict(duration_sec=14.5, event_id="E1", delivery="spoken")] * 4}, cfg)["hard_reject"]


def test_nonadjacent_fact_partition_preserves_source_order_and_requires_explicit_review(monkeypatch):
    monkeypatch.setenv("STEP01_ROUTE_A_PLANB_CROSS_SHOT", "1")
    from types import SimpleNamespace
    from step01_script_gen import lightweight_plan_two_stage as lpt

    novel = "甲是掌柜。众人围坐案前。乙出门查看货物。随后乙返回店里。甲后来才说明自己也是债主。丙恍然点头。"
    _, menu = lpt._source_menu(novel, CAP)

    def req(rid, ref):
        return {"id": rid, "statement": novel[slice(*menu[ref])], "delivery": "narration",
                "speaker": "", "source_id": ref, "anchor_id": ref}

    def fact(fid, event, claim, refs):
        return {"id": fid, "event_id": event, "claim": claim, "source_ids": refs,
                "requirements": [req("R" + ref[1:], ref) for ref in refs]}

    skeleton = {"characters": ["甲", "乙", "丙"], "fatal_victims": [],
                "events": [{"id": "E1", "summary": "初见掌柜", "kind": "铺垫"},
                           {"id": "E2", "summary": "查看货物", "kind": "推进"},
                           {"id": "E3", "summary": "回店后说明", "kind": "转折"}],
                "facts": [fact("F1", "E1", "甲是掌柜；甲后来才说明自己也是债主。", ["@1", "@5"]),
                          fact("F2", "E1", "众人围坐", ["@2"]),
                          fact("F3", "E2", "乙出门", ["@3"]),
                          fact("F4", "E3", "乙回店，丙点头", ["@4", "@6"])]}
    original = copy.deepcopy(skeleton)
    def propose(data):
        return route.propose_skeleton_fact_partition(data, route.skeleton_selection_catalog(data, menu, novel, CAP),
                                                     menu, novel, CAP, 100)
    candidate, notes = propose(skeleton)
    assert skeleton == original and candidate is not None and len(notes) == 1
    check = notes[0]
    assert check["semantic_approval"] is False and check["to_ids"] == ["F1", "F1.s1"]
    assert candidate["events"] == skeleton["events"] and candidate["fatal_victims"] == skeleton["fatal_victims"]
    assert [row["event_id"] for row in check["after_facts"]] == ["E1", "E3"]
    assert [row["source_ids"] for row in check["after_facts"]] == [["@1"], ["@5"]]
    assert [r for row in candidate["facts"] for r in row["requirements"] if r["id"] == "R5"] == [req("R5", "@5")]
    joint = route.skeleton_joint_selection_catalog(candidate, route.skeleton_selection_catalog(candidate, menu, novel, CAP), menu, novel, CAP, 100)
    assert not any(comp["status"] == "no_assignment_in_pool" for comp in joint["components"])
    from step01_script_gen.plan_voice_compiler import Span
    locks = [SimpleNamespace(uid=f["id"], event_id=f["event_id"], claim=f["claim"], sources=[Span(*menu[ref]) for ref in f["source_ids"]], requirements=[SimpleNamespace(uid=r["id"]) for r in f["requirements"]]) for f in candidate["facts"]]
    prepared = SimpleNamespace(lock=SimpleNamespace(facts=locks))
    proof = {"fact_partition_proofs": [{"from_fact_id": "F1", "to_fact_ids": ["F1", "F1.s1"],
             "approved": True, "early_excerpt": "甲是掌柜", "late_excerpt": "甲后来才说明自己也是债主", "explanation": "前后披露位置及完整身份均保留"}]}
    assert not route._fact_partition_review_errors(proof, prepared, novel, notes)
    for key, value in (("approved", False), ("late_excerpt", "甲是掌柜"), ("to_fact_ids", ["F1"])):
        invalid = copy.deepcopy(proof)
        invalid["fact_partition_proofs"][0][key] = value
        assert route._fact_partition_review_errors(invalid, prepared, novel, notes)
    assert route._fact_partition_review_errors({}, prepared, novel, notes)
    # Test actual ownership drift on the moved fact, not an unrelated row.
    next(f for f in locks if f.uid == "F1.s1").event_id = "E1"
    assert route._fact_partition_review_errors(proof, prepared, novel, notes)
    assert "fact_partition_proofs" in route.review_schema({"fact_partition_checks": notes})["schema"]["required"]
    for kind in ("no_clause", "fatal", "ambiguous", "already_ordered"):
        invalid = copy.deepcopy(skeleton)
        if kind == "no_clause":
            invalid["facts"][0]["claim"] = "甲是掌柜也是债主。"
        elif kind == "fatal":
            invalid["fatal_victims"] = [{"name": "甲", "event_id": "E3", "evidence_id": "@5", "flashback_evidence_id": ""}]
        elif kind == "ambiguous":
            invalid["facts"][2]["source_ids"].append("@5")
        else:
            invalid = candidate
        assert propose(invalid) == (None, [])


def test_embedded_comparative_quoted_term_preserves_exact_narration_and_rejects_speech(monkeypatch):
    from step01_script_gen import plan_voice_compiler as comp
    monkeypatch.setenv("STEP01_ROUTE_A_PLANB_CROSS_SHOT", "1")
    monkeypatch.setenv("STEP01_PLANB_CONTINUOUS_NARRATION", "1")
    monkeypatch.setenv("LIGHTWEIGHT_PLAN_SEMANTIC_REVIEW", "1")
    text = "众位管事用“挑刺”一般严苛的目光仔细查验各件货物，确定这些货物和此前所有登记的凭据一一对应，丝毫没有差别，如果不是亲自见过原样，他们一定会以为是昨天搬走的同一箱物件。"
    span = comp.Span(0, len(text))
    assert not comp.embedded_narration_term_witnesses(text, span)
    monkeypatch.setenv("STEP01_PLANB_ATTRIBUTED_VOICE", "1")
    witnesses = comp.embedded_narration_term_witnesses(text, span)
    assert len(witnesses) == 1 and witnesses[0].attribution == '用“挑刺”一般'
    cuts = comp.plan_continuous_narration_spans(text, span, cap=CAP)
    assert cuts and "".join(text[a:b] for a, b in cuts) == text
    for bad in (text.replace('用“挑刺”一般','问道“挑刺”一般'), text.replace('一般','，'), text.replace('用“挑刺”一般','用“挑刺”一般。')):
        assert not comp.embedded_narration_term_witnesses(bad, comp.Span(0, len(bad)))


def test_audible_self_speech_is_not_an_unspoken_thought(monkeypatch):
    monkeypatch.setenv("STEP01_ROUTE_A_PLANB_CROSS_SHOT", "1")
    from step01_script_gen import lightweight_plan_two_stage as lpt
    texts = ("主管低头看着账本，喃喃自语道：“什么时候才查得清楚？”", "主管心里默想：“什么时候才查得清楚？”")
    for i, novel in enumerate(texts):
        novel += '伙计说道：“我来帮忙。”'
        _, menu = lpt._source_menu(novel, CAP)
        quote = "什么时候才查得清楚？"
        ref = next(k for k, (a, b) in menu.items() if novel[a:b] == quote)
        helper_ref = next(k for k, (a, b) in menu.items() if novel[a:b] == "我来帮忙。")
        draft = {"characters": ["主管", "伙计"], "events": [{"id": "E1", "summary": "查账", "kind": "推进"}], "fatal_victims": [],
                 "facts": [{"id": "F1", "event_id": "E1", "claim": "主管担忧账目，伙计帮助", "source_ids": [ref, helper_ref],
                            "requirements": [{"id": "R1", "statement": quote, "delivery": "spoken" if i == 0 else "inner_monologue", "speaker": "主管", "source_id": ref, "anchor_id": ""},
                                             {"id": "R2", "statement": "我来帮忙。", "delivery": "spoken", "speaker": "伙计", "source_id": helper_ref, "anchor_id": ""}]}]}
        prepared = route.prepare(draft, novel, menu, CAP, 100)
        packet = route.semantic_review_packet(prepared, novel)
        checks = packet.get("spoken_checks", {}).get("R1", [])
        if i == 0:
            assert checks[0]["audible_self_speech_context"]["cue"] == "喃喃自语道"
            assert checks[0]["audible_self_speech_context"]["semantic_approval"] is False
        else:
            assert not any(row.get("audible_self_speech_context") for row in checks)


def test_review_footer_lists_every_shared_voice_attributed_proof_exactly(monkeypatch):
    monkeypatch.setenv("STEP01_PLANB_CARRIER_SKELETON", "1")
    witness = {"attribution": '用“挑刺”一般'}
    packet = {"narration_checks": {"R1": [{"voice_id": "V1", "attribution_witnesses": [witness]}],
                                    "R2": [{"voice_id": "V1", "attribution_witnesses": [witness]}]}}
    footer = route.semantic_review_output_footer(packet)
    assert 'narration_checks:R1/V1 explanation 必须逐字含 用“挑刺”一般' in footer
    assert 'narration_checks:R2/V1 explanation 必须逐字含 用“挑刺”一般' in footer


def test_episode_mount_overflow_reselects_only_strict_candidate_and_rechecks_semantics(monkeypatch):
    from shared import config
    from step01_script_gen import lightweight_plan_two_stage as lpt

    novel, _, skeleton = _sibling_fixture(monkeypatch)
    tails = [
        "原来这批货物以前早已由另一位商人付清货款，只因为路途艰险而迟迟不能送达。",
        "可是原先的主人已经在远方病故多年，众人始终不知道。",
    ]
    novel += "".join(tails)
    _, menu = lpt._source_menu(novel, CAP)
    for i, tail in enumerate(tails, 3):
        ref = next(k for k, v in menu.items() if novel[slice(*v)] == tail)
        skeleton["facts"].append({
            "id": f"F{i}", "event_id": "E1", "claim": tail, "source_ids": [ref],
            "requirements": [{"id": f"R{i + 1}", "statement": tail, "delivery": "narration",
                              "speaker": "", "source_id": ref, "anchor_id": ref}],
        })
    monkeypatch.setenv("STEP01_PLANB_EXACT_SPLIT_COST", "1")
    monkeypatch.setenv("EPISODE_SPLIT_ENABLED", "1")
    monkeypatch.setenv("STEP01_PLANB_CONTINUOUS_NARRATION", "1")
    cfg = {"hard_max_sec": 17.9, "max_count": 2, "target_comfort_sec": 17.9, "min_sec": 1}
    monkeypatch.setattr(config, "episode_split_settings", lambda: cfg)
    catalog = route.skeleton_selection_catalog(skeleton, menu, novel, CAP)
    selected = route.apply_skeleton_source_selection(skeleton, {"selections": [
        {"requirement_id": row["requirement_id"],
         "source_id": "@1.1" if row["requirement_id"] in ("R1", "R2") else row["candidates"][0][0],
         "anchor_id": row["anchor_id"]} for row in catalog
    ]}, catalog, menu)
    baseline = copy.deepcopy(selected)
    diag = route.diagnose_stage1(selected, novel, menu, CAP, 35.8)
    assert [p["code"] for p in diag["problems"]] == ["stage1_episode_capacity_overflow"]
    assert diag["episode_pressure"]["mandatory_voice_mount_floor_sec"] < 35.8 < diag["episode_pressure"]["mandatory_voice_event_floor_sec"]
    candidate, notes = route.repair_skeleton_combined_selection(skeleton, selected, catalog, menu, novel, CAP, 35.8)
    assert notes and selected == baseline
    strict = route.diagnose_stage1(candidate, novel, menu, CAP, 35.8)
    assert strict["prepared"] is not None and not strict["problems"]
    assert strict["episode_pressure"]["mandatory_voice_event_floor_sec"] <= 35.8
    assert all(not note["semantic_approval"] for note in notes)
    assert route.source_reselection_review_ids(candidate, {n["requirement_id"] for n in notes}) == {
        n["requirement_id"] for n in notes if n["delivery"] == "narration"}
    assert candidate["facts"][1:] == baseline["facts"][1:]
    import hashlib

    proof = {"source_protection": {
        "chapter_source_sha256": hashlib.sha256(novel.encode("utf8")).hexdigest(),
        "statement": baseline["facts"][0]["requirements"][0]["statement"],
        "source_excerpt": novel[slice(*menu["@1.1"])],
    }}
    original_catalog = copy.deepcopy(catalog)
    filtered = route._protect_prior_reviewed_source_catalog(selected, catalog, menu, novel, [proof])
    assert next(row for row in filtered if row["requirement_id"] == "R1")["candidates"] == [
        pair for pair in next(row for row in catalog if row["requirement_id"] == "R1")["candidates"]
        if pair[0] == "@1.1"]
    assert catalog == original_catalog and selected == baseline
    assert route.repair_skeleton_combined_selection(
        skeleton, selected, catalog, menu, novel, CAP, 35.8, replan_feedback=[proof]) == (selected, [])
    for key, bad_value in (("chapter_source_sha256", "other"), ("statement", "不同义务"),
                           ("source_excerpt", "原文未出现的伪造证据")):
        bad = copy.deepcopy(proof)
        bad["source_protection"][key] = bad_value
        assert route.repair_skeleton_combined_selection(
            skeleton, selected, catalog, menu, novel, CAP, 35.8, replan_feedback=[bad]) == (candidate, notes)
    cfg["hard_max_sec"] = cfg["target_comfort_sec"] = 17.5
    assert route.repair_skeleton_combined_selection(skeleton, selected, catalog, menu, novel, CAP, 35) == (selected, [])



def test_exact_frozen_voice_events_are_unavoidable_floor_without_visual_assumptions(monkeypatch):
    from step01_script_gen.episode_split import diagnose_stage1_episode_pressure

    monkeypatch.setenv("STEP01_ROUTE_A_PLANB_CROSS_SHOT", "1")
    monkeypatch.setenv("STEP01_PLANB_EXACT_SPLIT_COST", "1")
    cfg = {"hard_max_sec": 15, "max_count": 4}
    data = {"events": [{"id": f"E{i}"} for i in range(4)]}
    metric = {"units": [{"duration_sec": 14, "event_id": f"E{i}", "delivery": "narration"}
                        for i in range(4)], "complete_obligations": True, "failed_groups": []}
    pressure = diagnose_stage1_episode_pressure(data, metric, cfg)
    assert pressure["mandatory_voice_mount_floor_sec"] == 58
    assert pressure["mandatory_voice_event_floor_sec"] == 66
    assert pressure["mandatory_voice_event_floor_proven"] and pressure["hard_reject"]
    assert pressure["required_event_boundary_count"] == 4
    for invalid in ({}, {"events": [{"id": "E0"}]}, {"events": data["events"] + [data["events"][0]]}):
        r = diagnose_stage1_episode_pressure(invalid, metric, cfg)
        assert not r["mandatory_voice_event_floor_proven"] and not r["hard_reject"]
    assert not diagnose_stage1_episode_pressure(data, {**metric, "complete_obligations": False}, cfg)["hard_reject"]
    monkeypatch.setenv("STEP01_PLANB_EXACT_SPLIT_COST", "0")
    assert not diagnose_stage1_episode_pressure(data, metric, cfg)["hard_reject"]


def test_exact_narration_clause_source_options_preserve_old_ids_and_quoted_speech(monkeypatch):
    from step01_script_gen import lightweight_plan_two_stage as lpt

    monkeypatch.setenv("STEP01_ROUTE_A_PLANB_CROSS_SHOT", "1")
    monkeypatch.setenv("STEP01_PLANB_CONTINUOUS_NARRATION", "1")
    novel = ("甲早已代为付清全部货款，运输路途异常遥远，商人至今未能按时送达，"
             "其中有一批货物已经折损，而乙对此事完全不知情。"
             "门外下起细雨，乙合上厚重门板，甲独自在房内等候。"
             "甲说道：“你务必要仔细核对所有账册，切不可遗漏任何证据，明天再如实向掌柜说明。”")
    monkeypatch.setenv("STEP01_PLANB_EXACT_SPLIT_COST", "0")
    _, before = lpt._source_menu(novel, CAP)
    monkeypatch.setenv("STEP01_PLANB_EXACT_SPLIT_COST", "1")
    table, after = lpt._source_menu(novel, CAP)
    assert all(after[k] == v for k, v in before.items())
    new = {k: novel[slice(*v)] for k, v in after.items() if k not in before}
    assert "其中有一批货物已经折损" in new.values()
    assert "乙合上厚重门板" in new.values()
    assert new and all(k in table and "." in k for k in new)
    quote_pos = novel.index("“")
    assert all(after[k][1] <= quote_pos for k in new)
    monkeypatch.setenv("STEP01_PLANB_CONTINUOUS_NARRATION", "0")
    _, old_mode = lpt._source_menu(novel, CAP)
    assert all(k not in old_mode for k in new)


def test_exact_adjacent_clause_options_preserve_short_semantic_tail_and_old_ids(monkeypatch):
    from step01_script_gen import lightweight_plan_two_stage as lpt

    monkeypatch.setenv("STEP01_ROUTE_A_PLANB_CROSS_SHOT", "1")
    monkeypatch.setenv("STEP01_PLANB_CONTINUOUS_NARRATION", "1")
    monkeypatch.setenv("STEP01_PLANB_EXACT_SPLIT_COST", "1")
    novel = ("他一路向北奔波，饥寒，终于遇见了守城将领，名叫周宁。"
             "甲说道：“我已经找到守城将领，名叫周宁。”")
    table, menu = lpt._source_menu(novel, CAP)
    texts = {key: novel[slice(*span)] for key, span in menu.items()}
    original = {"@1": "他一路向北奔波，饥寒，终于遇见了守城将领，名叫周宁。",
                "@1.1": "他一路向北奔波", "@1.2": "终于遇见了守城将领",
                "@2": "甲说道：", "@3": "我已经找到守城将领，名叫周宁。"}
    assert all(texts[key] == value for key, value in original.items())
    added = {key: text for key, text in texts.items() if key not in original}
    assert "终于遇见了守城将领，名叫周宁。" in added.values()
    assert "他一路向北奔波，饥寒" in added.values()
    assert "饥寒，终于遇见了守城将领" in added.values()
    assert 0 < len(added) <= 4 and all(key.startswith("@1.") and key in table for key in added)
    assert all(menu[key][1] <= novel.index("“") for key in added)
    assert "他一路向北奔波，终于遇见了守城将领" not in texts.values()
    assert lpt._source_menu(novel, CAP) == (table, menu)


def test_parenthetical_boundaries_inside_quote_are_exact_optional_sources(monkeypatch):
    from step01_script_gen import lightweight_plan_two_stage as lpt

    monkeypatch.setenv("STEP01_ROUTE_A_PLANB_CROSS_SHOT", "1")
    monkeypatch.setenv("STEP01_PLANB_CONTINUOUS_NARRATION", "1")
    monkeypatch.setenv("STEP01_PLANB_EXACT_SPLIT_COST", "1")
    monkeypatch.setenv("LIGHTWEIGHT_PLAN_SEMANTIC_REVIEW", "1")
    novel = "甲说道：“这件事由守卫（守卫平日负责看门。此称呼后来才更改）、侍从共同承担。你明白吗？”"
    monkeypatch.setenv("STEP01_PLANB_ATTRIBUTED_VOICE", "0")
    _, before = lpt._source_menu(novel, CAP)
    monkeypatch.setenv("STEP01_PLANB_ATTRIBUTED_VOICE", "1")
    table, after = lpt._source_menu(novel, CAP)
    assert all(after[k] == v for k, v in before.items())
    added = {key: novel[slice(*span)] for key, span in after.items() if key not in before}
    assert "这件事由守卫" in added.values()
    assert "守卫平日负责看门。此称呼后来才更改" in added.values()
    assert "、侍从共同承担。你明白吗？" in added.values()
    assert all("（" not in text and "）" not in text and key in table for key, text in added.items())
    for bad in (novel.replace("）", ""), novel.replace("（守卫", "（（守卫").replace("更改）", "更改））")):
        monkeypatch.setenv("STEP01_PLANB_ATTRIBUTED_VOICE", "0")
        _, baseline = lpt._source_menu(bad, CAP)
        monkeypatch.setenv("STEP01_PLANB_ATTRIBUTED_VOICE", "1")
        _, current = lpt._source_menu(bad, CAP)
        assert current == baseline


def test_adjacent_visual_mount_recovery_is_maximum_local_one_to_one_not_approval():
    def beat(event, vid="", visual=(), fatal=()):
        return {"event_id": event, "voice_id": vid, "visual_ids": list(visual),
                "fatal_victims": list(fatal)}

    draft = {"shot_beats": [
        beat("E1", visual=["R1"]), beat("E1", "V1"), beat("E1", visual=["R2"]),
        beat("E1", "V2"), beat("E2", visual=["R3"]), beat("E2", "V3", fatal=["某人"]),
        beat("E2", visual=["R4"], fatal=["某人"]), beat("E2", "V4"),
    ]}

    def option(vid):
        return {"voice_id": vid, "source_id": "@1", "source_basis": "existing_source"}

    catalog = {"co_mount_suggestions": [
        {"visual_id": "R1", "event_id": "E1", "compatible_voice_mounts": [option("V1")]},
        {"visual_id": "R2", "event_id": "E1", "compatible_voice_mounts": [option("V1"), option("V2")]},
        {"visual_id": "R3", "event_id": "E2", "compatible_voice_mounts": [option("V2"), option("V3"), option("V4")]},
        {"visual_id": "R4", "event_id": "E2", "compatible_voice_mounts": [option("V4")]},
    ]}
    before = copy.deepcopy(draft)
    result = route.propose_adjacent_stage2_visual_mounts(draft, catalog)
    assert [(x["visual_id"], x["voice_id"]) for x in result] == [("R1", "V1"), ("R2", "V2")]
    assert all(x["semantic_approval"] is False for x in result) and draft == before
    duplicate = copy.deepcopy(draft)
    duplicate["shot_beats"][3]["voice_id"] = "V1"
    assert not route.propose_adjacent_stage2_visual_mounts(duplicate, catalog)
    from step01_script_gen import lightweight_plan_two_stage as lpt

    text = lpt._stage2_adjacent_mount_feedback([{"evidence": {
        "adjacent_mount_proposals": result, "required_standalone_reduction": 2}}])
    assert all(x in text for x in ("R1", "V1", "R2", "V2", "semantic_approval"))
    assert not lpt._stage2_adjacent_mount_feedback([{"evidence": {}}])


def test_stage2_occupied_voice_visual_mount_requires_same_event_and_common_source():
    draft = {"shot_beats": [
        {"voice_id": "", "event_id": "E1", "visual_ids": ["R1"], "fatal_victims": []},
        {"voice_id": "V1", "event_id": "E1", "visual_ids": ["R2"], "fatal_victims": []},
        {"voice_id": "", "event_id": "E2", "visual_ids": ["R3"], "fatal_victims": []},
    ]}

    def option(ref):
        return {"voice_id": "V1", "source_id": ref, "source_basis": "existing_source"}

    catalog = {"co_mount_suggestions": [
        {"visual_id": "R1", "compatible_voice_mounts": [option("@1"), option("@2")]},
        {"visual_id": "R2", "compatible_voice_mounts": [option("@2"), option("@3")]},
        {"visual_id": "R3", "compatible_voice_mounts": [option("@2")]},
    ]}
    before = copy.deepcopy(draft)
    result = route.propose_adjacent_stage2_shared_visual_mounts(draft, catalog)
    assert len(result) == 1 and draft == before
    assert result[0]["visual_id"] == "R1" and result[0]["source_id"] == "@2"
    assert result[0]["existing_visual_ids"] == ["R2"] and result[0]["semantic_approval"] is False
    different = copy.deepcopy(catalog)
    different["co_mount_suggestions"][1]["compatible_voice_mounts"] = [option("@3")]
    assert not route.propose_adjacent_stage2_shared_visual_mounts(draft, different)
    fatal = copy.deepcopy(draft)
    fatal["shot_beats"][0]["fatal_victims"] = ["某人"]
    assert not route.propose_adjacent_stage2_shared_visual_mounts(fatal, catalog)


def test_narration_only_roster_projection_is_fail_closed_and_preserves_obligations(monkeypatch):
    novel, menu, candidate = _sibling_fixture(monkeypatch)
    label = "院内查验人员"
    candidate["characters"].extend([label, "无依据名"])
    candidate["facts"][0]["requirements"][0]["statement"] = label + "核查封条"
    before = copy.deepcopy(candidate)
    known = ["甲", "乙"]
    assert route.prune_unreferenced_chapter_roster(candidate, known, menu, novel) == (candidate, [])
    fixed, notes = route.prune_unreferenced_chapter_roster(
        candidate, known, menu, novel, allow_narration_mentions=True,
    )
    assert notes == [{"code": "chapter_roster_narration_only_mention_pruned",
                      "name": label, "requirement_ids": ["R1"]}]
    assert fixed["characters"] == known + ["无依据名"]
    assert candidate == before
    assert {k: v for k, v in fixed.items() if k != "characters"} == {
        k: v for k, v in candidate.items() if k != "characters"}
    assert route.prune_unreferenced_chapter_roster(
        fixed, known, menu, novel, allow_narration_mentions=True,
    ) == (fixed, [])
    variants = []
    for delivery in ("spoken", "inner_monologue", "visual"):
        altered = copy.deepcopy(candidate)
        altered["facts"][0]["requirements"][0]["delivery"] = delivery
        variants.append(altered)
    altered = copy.deepcopy(candidate)
    altered["facts"][0]["requirements"][0]["speaker"] = label
    variants.append(altered)
    altered = copy.deepcopy(candidate)
    altered["events"][0]["summary"] += label
    variants.append(altered)
    altered = copy.deepcopy(candidate)
    altered["facts"][0]["claim"] += label
    variants.append(altered)
    altered = copy.deepcopy(candidate)
    altered["fatal_victims"].append({"name": label, "event_id": "E1",
                                    "evidence_id": "@1.1", "flashback_evidence_id": ""})
    variants.append(altered)
    altered = copy.deepcopy(candidate)
    altered["unexpected_actor_field"] = label
    variants.append(altered)
    altered = copy.deepcopy(candidate)
    altered["facts"][0]["source_ids"].append("@missing")
    variants.append(altered)
    for altered in variants:
        assert route.prune_unreferenced_chapter_roster(
            altered, known, menu, novel, allow_narration_mentions=True,
        ) == (altered, [])
    assert route.prune_unreferenced_chapter_roster(
        candidate, known, menu, novel + label, allow_narration_mentions=True,
    ) == (candidate, [])
    assert route.prune_unreferenced_chapter_roster(
        candidate, known, menu, novel, allow_narration_mentions=True,
        address_forms={"甲": [{"text": label}]},
    ) == (candidate, [])


@pytest.mark.parametrize("scheduler", ["main", "legacy"])
@pytest.mark.parametrize("approve", [True, False])
def test_narration_only_roster_projection_requires_positive_review(monkeypatch, scheduler, approve):
    from tests.step01_script_gen.test_route_a_planB_stage1_contract_fix import _review_payload
    from tests.step01_script_gen.test_route_a_v2_five_run_batch3_feedback_and_e2e import _build_stage2_with_visuals_and_fatal

    novel, menu, skeleton = _sibling_fixture(monkeypatch)
    monkeypatch.setenv("STEP01_PLANB_CARRIER_SKELETON", "1")
    label = "院内查验人员"
    skeleton["characters"].append(label)
    skeleton["facts"][0]["requirements"][0]["statement"] = label + "核查木箱封条"
    selection = {"selections": [
        {"requirement_id": "R1", "source_id": "@1.2", "anchor_id": ""},
        {"requirement_id": "R2", "source_id": "@1.2", "anchor_id": ""},
        {"requirement_id": "R3", "source_id": "@3", "anchor_id": "@3"},
    ]}
    catalog = route.skeleton_selection_catalog(skeleton, menu, novel, CAP)
    candidate = route.apply_skeleton_source_selection(skeleton, selection, catalog, menu)
    known = ["甲", "乙"]
    fixed, notes = route.prune_unreferenced_chapter_roster(
        candidate, known, menu, novel, allow_narration_mentions=True,
    )
    assert notes[0]["requirement_ids"] == ["R1"]
    prepared = route.prepare(fixed, novel, menu, CAP, 100, known_characters=known)
    stage2 = _build_stage2_with_visuals_and_fatal(prepared, menu)
    packets = []

    def reviewer(packet):
        packets.append(copy.deepcopy(packet))
        assert label not in packet["characters"]
        assert "R1" in packet["provisional_reselect_review_ids"]
        assert "R1" in packet["narration_checks"]
        assert any(label in q["statement"] for fact in packet["facts"] for q in fact["requirements"])
        answer = _review_payload(packet)
        if not approve:
            answer["narration_proofs"] = [p for p in answer["narration_proofs"] if p["requirement_id"] != "R1"]
        return answer

    svc = _StubSvc([skeleton, selection, stage2])
    result = _run_scheduler(scheduler, novel, svc, budget_max=100, semantic_reviewer=reviewer,
                            known_characters=known, prior_handoff={"characters": {"甲": {"alive": True}}})
    assert packets, result.get("failure")
    assert bool(result["executable"]) is approve
    assert ("voice_lock_beats" in svc.schemas) is approve


def test_voice_only_continuous_mount_reconstructs_exact_unavailable_source(monkeypatch):
    from dataclasses import replace
    from step01_script_gen import lightweight_plan as lw
    from step01_script_gen import lightweight_plan_two_stage as lpt
    from tests.step01_script_gen.test_route_a_planB_cross_shot import _TwoStageSvc, _enable_planb, _menu_ref

    _enable_planb(monkeypatch)
    monkeypatch.setenv("STEP01_PLANB_CONTINUOUS_NARRATION", "1")
    a = "值班员每天清晨都要仔细逐项核对全部登记编号和每一件货物封条并向主管递交完整记录，"
    b = "只有完成所有记录的复核并确认封条与登记完全一致才能准许货物入库。"
    spoken = "请继续核验。"
    novel = a + "\n\n" + b + "值班员说：“" + spoken + "”"
    _, menu = lpt._source_menu(novel, CAP)
    a_ref, b_ref, spoken_ref = (_menu_ref(novel, menu, t) for t in (a, b, spoken))
    stage1 = {"characters": ["值班员"], "fatal_victims": [],
              "events": [{"id": "E1", "summary": "核验记录", "kind": "推进"}],
              "facts": [{"id": "F1", "event_id": "E1", "claim": "核验入库的条件",
                         "source_ids": [a_ref, b_ref, spoken_ref], "requirements": [
                             {"id": "R1", "statement": a, "delivery": "narration",
                              "speaker": "", "source_id": a_ref, "anchor_id": ""},
                             {"id": "R2", "statement": b, "delivery": "narration",
                              "speaker": "", "source_id": b_ref, "anchor_id": ""},
                             {"id": "R3", "statement": spoken, "delivery": "spoken",
                              "speaker": "值班员", "source_id": spoken_ref, "anchor_id": ""},
                         ]}]}
    prepared = route.prepare(stage1, novel, menu, CAP, 680)
    unit = prepared.lock.units[0]
    assert unit.requirement_ids == ("R1", "R2") and unit.cross_shot_kind == "continuous_narration"
    assert not route._covering_menu_refs(unit.span, menu)
    data = {"unsupported_fact_ids": [], "shot_beats": [
        {"event_id": "E1", "text": "交代核验条件", "purpose": "旁白", "source_id": a_ref,
         "voice_id": "V1", "visual_ids": [], "fatal_victims": []},
        {"event_id": "E1", "text": "值班员交代命令", "purpose": "对白", "source_id": spoken_ref,
         "voice_id": "V2", "visual_ids": [], "fatal_victims": []},
    ], "end_hook": "", "hook_voice_ids": []}
    assert route.bind_diagnostics(data, prepared, menu, novel)["issues"]
    changed, augmented, notes = route.stage2_co_source_menu(data, prepared, menu, novel, normalize=True)
    derived = f"@ctx:{unit.span.start}:{unit.span.end}"
    assert changed["shot_beats"][0]["source_id"] == derived
    assert notes[0]["code"] == "stage2_locked_voice_only_source"
    assert augmented[derived] == (unit.span.start, unit.span.end)
    assert not route.bind_diagnostics(changed, prepared, augmented, novel)["issues"]
    assert route.stage2_co_source_menu(changed, prepared, menu, novel) == (changed, augmented, [])
    assert route.stage2_co_source_menu(changed, prepared, menu, novel, normalize=True) == (changed, augmented, [])
    assert data["shot_beats"][0]["source_id"] == a_ref

    for field, value in (("event_id", "E2"), ("source_id", spoken_ref),
                         ("source_id", "@ctx:0:1"), ("visual_ids", ["R1"]), ("fatal_victims", ["值班员"])):
        invalid = copy.deepcopy(data)
        invalid["shot_beats"][0][field] = value
        _, entries, proposed = route.stage2_co_source_menu(invalid, prepared, menu, novel, normalize=True)
        assert derived not in entries and not any(n["code"] == "stage2_locked_voice_only_source" for n in proposed)
    duplicate = copy.deepcopy(data)
    duplicate["shot_beats"].append(copy.deepcopy(duplicate["shot_beats"][0]))
    assert route.stage2_co_source_menu(duplicate, prepared, menu, novel, normalize=True)[1] == menu
    borrowed = copy.deepcopy(changed)
    borrowed["shot_beats"][1]["source_id"] = derived
    assert route.stage2_co_source_menu(borrowed, prepared, menu, novel)[1] == menu
    for altered in (replace(unit, cross_shot_spans=((0, 1), (2, len(unit.text)))),
                    replace(unit, text="伪" + unit.text[1:]),
                    replace(unit, cross_shot_kind="closed_quote")):
        broken = replace(prepared, lock=replace(prepared.lock, units=(altered, *prepared.lock.units[1:])))
        assert route.stage2_co_source_menu(data, broken, menu, novel, normalize=True)[1] == menu
    full = {**menu, "@complete": (unit.span.start, unit.span.end)}
    assert route.stage2_co_source_menu(data, prepared, full, novel, normalize=True)[1] == full
    result = lw.generate_lightweight_outline_result(novel, service=_TwoStageSvc(stage1, data), budget_max=680)
    assert result["executable"], result.get("failure")
    assert not lpt.evidence_lock_plan_problems(result["plan"], novel)


def test_proven_late_identity_boundary_projection_preserves_history_and_state():
    import hashlib
    from shared.plan_cache import plan_digest
    from step01_v2.actor_identity import bind_identity_review_refs, identity_evidence_catalog
    from step01_v2.compiler import SpatialIrError
    from step01_v2.handoff import (
        _project_identity_boundary, native_opening_contract, native_opening_issues,
        validate_identity_handoff_projection,
    )

    novel = "The supervisor's name was Alice. Alice was the only supervisor."
    voice = {"stage1": {"characters": ["Alice"]}, "lock": {
        "source_revision": hashlib.sha256(novel.encode()).hexdigest(),
        "facts": [{"uid": "F1", "sources": [{"start": 0, "end": len(novel)}]}],
    }}
    plan = {"voice_contract": voice, "lightweight_plan": {"route": "two_stage_v2",
            "voice_lock_sha256": plan_digest(voice)}}
    catalog = identity_evidence_catalog(plan, novel)
    refs = [r for r, row in catalog.items() if row["excerpt"] != novel]
    proof = bind_identity_review_refs(
        {"groups": [{"canonical": "Alice", "aliases": ["supervisor"], "source_refs": refs}]},
        call_id="independent-review", plan=plan, novel_text=novel,
    )
    location = {"space_id": "warehouse", "region_id": "office"}
    actors = [{"id": "old_alias", "name": "supervisor"}, {"id": "old_name", "name": "Alice"}]
    source = {"actors": actors, "shots": [{"actor_id": "old_alias"}, {"actor_id": "old_name"}],
              "spaces": [{"id": "warehouse", "regions": ["office"]}]}
    handoff = {"schema": "step01.director-handoff/1", "source_binding": {"ir_sha256": plan_digest(source)},
               "actors": {r["id"]: {"name": r["name"], "location": location} for r in actors},
               "props": {"ledger": {"label": "ledger", "state": "held", "actor_id": "old_name"}}}
    history = [{"source": source, "handoff": handoff, "legacy": {},
                "positions": [{"old_alias": location, "old_name": location}]}]
    original = copy.deepcopy((handoff, history))
    assert _project_identity_boundary(handoff, None, plan, []) == handoff
    effective = _project_identity_boundary(handoff, proof, plan, history)
    receipt = effective["identity_handoff_projection"]
    assert effective["actors"] == {"old_name": handoff["actors"]["old_name"]}
    assert effective["props"] == handoff["props"]
    assert receipt["retired"] == [{"actor_id": "old_alias", "name": "supervisor",
                                   "representative_id": "old_name", "representative_name": "Alice"}]
    assert (handoff, history) == original
    assert effective == _project_identity_boundary(handoff, proof, plan, history)
    assert _project_identity_boundary(effective, proof, plan, []) == effective
    opening = native_opening_contract(effective, source)
    valid = {"actors": opening["actors"], "props": opening["props"], "spaces": opening["spaces"],
             "scene_objects": opening["scene_objects"], "initial": opening["initial"]}
    assert not native_opening_issues(valid, opening)
    for bad in (
        {**valid, "actors": [*valid["actors"], {"id": "old_alias", "name": "supervisor"}]},
        {**valid, "actors": [*valid["actors"], {"id": "another_id", "name": "supervisor"}]},
        {**valid, "initial": {**valid["initial"], "props": {}}},
    ):
        assert native_opening_issues(bad, opening)
    changed = copy.deepcopy(receipt)
    changed["retired"][0]["representative_name"] = "Other"
    with pytest.raises(SpatialIrError, match="digest changed"):
        validate_identity_handoff_projection(changed, valid["actors"])

    for defect in ("location", "cooccurrence", "divergent_state", "multiple_holders", "death", "state",
                   "ownership", "missing_history"):
        raw = copy.deepcopy(handoff)
        hist = copy.deepcopy(history)
        if defect == "location":
            raw["actors"]["old_alias"]["location"] = {"space_id": "other", "region_id": "elsewhere"}
        elif defect == "cooccurrence":
            hist[0]["source"]["shots"] = [{"actors": ["old_alias", "old_name"]}]
        elif defect == "divergent_state":
            hist[0]["positions"][0]["old_alias"] = {"space_id": "other", "region_id": "elsewhere"}
        elif defect == "multiple_holders":
            raw["props"]["other"] = {"label": "other", "state": "held", "actor_id": "old_alias"}
        elif defect == "death":
            hist[0]["legacy"]["characters"] = {"Alice": {"alive": True}, "supervisor": {"alive": False}}
        elif defect == "state":
            hist[0]["legacy"]["persistent_states"] = {"injuries": [{"character": "supervisor"}]}
        elif defect == "ownership":
            hist[0]["legacy"]["persistent_states"] = {"prop_owners": {
                "owners": [{"owner": "supervisor", "prop": "missing"}]}}
        else:
            hist = []
        if hist:
            hist[0]["handoff"] = raw
        with pytest.raises(SpatialIrError) as error:
            _project_identity_boundary(raw, proof, plan, hist)
        assert error.value.code == "HANDOFF_IDENTITY_PROJECTION_INVALID"
    opposite = copy.deepcopy(handoff)
    opposite["props"]["ledger"]["actor_id"] = "old_alias"
    other_history = [{**history[0], "handoff": opposite}]
    flipped = _project_identity_boundary(opposite, proof, plan, other_history)
    assert set(flipped["actors"]) == {"old_alias"} and flipped["props"] == opposite["props"]
