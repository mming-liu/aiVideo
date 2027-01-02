"""Post-selection repair retains exact utterances and requires independent approval."""
from copy import deepcopy

import pytest

from step01_script_gen import plan_voice_route as route


def fixture():
    pieces = ["值班员进入酒家。", "酒家原来是驿站改建的。", "店内四人静候消息。"]
    novel = pieces[0] + '值班员说：“' + pieces[1] + '”' + pieces[2]
    menu = {f"@{i}": (novel.index(piece), novel.index(piece) + len(piece)) for i, piece in enumerate(pieces, 1)}
    def req(i):
        return {"id": f"R{i}", "statement": pieces[i-1], "delivery": "spoken" if i == 2 else "narration",
                "speaker": "值班员" if i == 2 else "", "source_id": f"@{i}", "anchor_id": ""}
    plan = {"characters": ["值班员", "无结构标签"], "fatal_victims": [], "events": [
        {"id": "E1", "summary": "酒家内外场面", "kind": "铺垫"}, {"id": "E2", "summary": "酒家背景", "kind": "背景"}],
        "facts": [{"id": "F1", "event_id": "E1", "claim": pieces[0] + pieces[2], "source_ids": ["@1", "@3"], "requirements": [req(1), req(3)]},
                  {"id": "F2", "event_id": "E2", "claim": pieces[1], "source_ids": ["@2"], "requirements": [req(2)]}]}
    return novel, menu, plan


def test_roster_prune_preserves_all_requirements_and_requires_approval():
    novel, menu, plan = fixture()
    pruned, records = route.propose_roster_only_prune(plan, ["值班员"], menu, novel)
    assert pruned["characters"] == ["值班员"] and len(records) == 1
    assert {k:v for k,v in pruned.items() if k != "characters"} == {k:v for k,v in plan.items() if k != "characters"}
    checks = records
    assert route._roster_prune_review_errors({"findings": []}, novel, checks)
    payload = {"roster_prune_proofs": [{"name": "无结构标签", "approved": True, "source_excerpt": "值班员进入酒家。", "explanation": "没有独立物理演员"}]}
    assert not route._roster_prune_review_errors(payload, novel, checks)
    payload["roster_prune_proofs"][0]["approved"] = False
    assert route._roster_prune_review_errors(payload, novel, checks)
    for delivery in ("visual", "spoken"):
        bad = deepcopy(plan); bad["facts"][0]["requirements"][0].update(statement="无结构标签入画", delivery=delivery)
        if delivery == "spoken": bad["facts"][0]["requirements"][0]["speaker"] = "无结构标签"
        assert not route.propose_roster_only_prune(bad, ["值班员"], menu, novel)[1]
    dead = deepcopy(plan); dead["fatal_victims"] = [{"name": "无结构标签", "event_id": "E1", "evidence_id": "@1", "flashback_evidence_id": ""}]
    assert not route.propose_roster_only_prune(dead, ["值班员"], menu, novel)[1]


def test_post_selection_event_merge_only_actual_interleaving():
    novel, menu, plan = fixture()
    known = ["值班员"]
    pruned, roster = route.propose_roster_only_prune(plan, known, menu, novel)
    merged, changes = route.propose_selected_adjacent_event_merge(pruned, menu, novel, 15, 680, known_characters=known)
    assert len(changes) == 1 and changes[0]["from_ids"] == ["E1", "E2"]
    assert [f["event_id"] for f in merged["facts"]] == ["E1", "E1"]
    for x,y in zip(pruned["facts"], merged["facts"], strict=True):
        assert {k:v for k,v in x.items() if k != "event_id"} == {k:v for k,v in y.items() if k != "event_id"}
    diagnosed = route.diagnose_stage1(merged, novel, menu, 15, 680, known_characters=known)
    assert not diagnosed["problems"]
    packet = route.semantic_review_packet(diagnosed["prepared"], novel, required_event_merges=[*roster, *changes])
    assert packet["roster_prune_checks"] and packet["event_merge_checks"]
    assert "roster_prune_proofs" in route.review_schema(packet)["schema"]["required"]
    assert route.evaluate_semantic_review_payload({"findings": []}, diagnosed["prepared"], novel_text=novel,
                                                 required_event_merges=[*roster,*changes])["is_legal_empty"] is False
    changed = deepcopy(pruned); changed["events"][1]["kind"] = "回忆"
    assert not route.propose_selected_adjacent_event_merge(changed, menu, novel, 15, 680, known_characters=known)[1]


@pytest.mark.parametrize("change", [None, "fatal", "visual", "event", "overlap", "duplicate", "foreign_source", "cross_shot", "complete_cross_shot", "visual_inside"])
def test_stage2_unique_contiguous_voice_block_relocation(change):
    from types import SimpleNamespace
    from step01_script_gen import plan_voice_route as route

    menu = {f"@{i}": (i * 10, i * 10 + 5) for i in range(1, 9)}
    units = [SimpleNamespace(sequence=i, event_id="E1", span=route.Span(*menu[f"@{i}"]),
                             cross_shot_spans=[]) for i in range(1, 9)]
    prepared = SimpleNamespace(lock=SimpleNamespace(units=units))
    def beat(i):
        return {"event_id": "E1", "voice_id": f"V{i}", "source_id": f"@{i}",
                "visual_ids": [], "fatal_victims": [], "text": f"beat{i}", "purpose": "fixture"}
    outside = {"event_id": "E1", "voice_id": "", "source_id": "@7", "visual_ids": ["R9"], "fatal_victims": []}
    beats = [beat(1), outside, beat(5), beat(6), beat(7), beat(2), beat(3), beat(4), beat(8)]
    data = {"shot_beats": beats, "hook_voice_ids": ["V8"], "end_hook": "keep"}
    if change == "fatal":
        beats[3]["fatal_victims"] = ["someone"]
    elif change == "visual":
        beats[3]["visual_ids"] = ["R1"]
    elif change == "event":
        beats[3]["event_id"] = "E2"
    elif change == "overlap":
        menu["@4"] = (40, 55)
    elif change == "duplicate":
        beats[3]["voice_id"] = "V7"
    elif change == "foreign_source":
        beats[3]["source_id"] = "@2"
    elif change == "cross_shot":
        units[5].cross_shot_spans = [(60, 63)]
    elif change == "complete_cross_shot":
        units[5].cross_shot_spans = [(0, 2), (2, 5)]
        units[5].cross_shot_kind = "continuous_narration"
        units[5].text = "12345"
    elif change == "visual_inside":
        beats.insert(4, dict(outside))
    before = deepcopy(data)
    result = route.propose_voice_block_order_repair(data, prepared, menu)
    assert data == before
    if change not in (None, "complete_cross_shot"):
        assert result is None
        return
    relocated, receipt = result
    assert relocated["shot_beats"] == [beats[i] for i in (0, 1, 5, 6, 7, 2, 3, 4, 8)]
    assert relocated["hook_voice_ids"] == ["V8"] and relocated["end_hook"] == "keep"
    assert receipt["earlier_voice_ids"] == ["V2", "V3", "V4"]
