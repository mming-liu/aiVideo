"""Source-placement provenance is not permission to invent an arrival."""
import copy
import hashlib

import pytest

from shared.plan_cache import plan_digest
from step01_v2.compiler import SpatialIrError
from step01_v2.source_placement import build_placement_review_packet, verify_placement_review


def _case():
    novel = "平时店主独自经营。今日三人在店内围桌而坐，其中一人是旅客甲。"
    excerpt = "今日三人在店内围桌而坐，其中一人是旅客甲。"
    start = novel.index(excerpt)
    voice = {"lock": {"source_revision": hashlib.sha256(novel.encode()).hexdigest(),
                      "facts": [{"uid": "F1", "sources": [{"start": 0, "end": start}]},
                                {"uid": "F2", "sources": [{"start": start, "end": len(novel)}]}]}}
    plan = {"voice_contract": voice,
            "lightweight_plan": {"route": "two_stage_v2", "voice_lock_sha256": plan_digest(voice)},
            "fact_locks": {"f01": {"evidence_spans": [novel[:start]]},
                           "f02": {"evidence_spans": [excerpt]}},
            "shot_beats": ["节拍：经营情况｜原文依据：" + novel[:start] + "｜载体：旁白",
                           "节拍：今日坐客｜原文依据：" + excerpt + "｜载体：画面"]}
    from_loc = {"space_id": "road", "region_id": "wagon"}
    target = {"space_id": "inn", "region_id": "table"}
    event = {"op": "move", "actor_id": "a", "to": target, "basis": "已坐在桌边",
             "placement": {"mode": "established_after_cut", "evidence": [
                 {"fact_id": "f02", "lock_fact_id": "F2", "beat_ref": 2,
                  "start": start, "end": len(novel), "excerpt": excerpt}]}}
    source = {"plan_sha256": plan_digest(plan), "actors": [{"id": "a", "name": "旅客甲"}],
              "spaces": [{"id": "road", "regions": [{"id": "wagon"}]},
                         {"id": "inn", "regions": [{"id": "table"}]}],
              "shots": [{"beat_refs": [1], "frames": {"first": {"events": []}}},
                        {"beat_refs": [2], "frames": {"first": {"events": [event]}}}]}
    return source, plan, novel, from_loc


def _packet(case):
    source, plan, novel, prior = case
    return build_placement_review_packet(source, plan, novel, shot_index=1, event_index=0, before=prior)


def test_source_placement_binds_actual_actor_state_event_and_frozen_source():
    case = _case()
    packet = _packet(case)
    assert packet["actor"] == {"id": "a", "name": "旅客甲"}
    assert packet["before"] == case[3]
    assert packet["event"] == case[0]["shots"][1]["frames"]["first"]["events"][0]
    assert packet["plan_sha256"] == plan_digest(case[1])
    assert packet["source_sha256"] == case[1]["voice_contract"]["lock"]["source_revision"]
    assert packet["packet_sha256"] == plan_digest({k: v for k, v in packet.items() if k != "packet_sha256"})


@pytest.mark.parametrize("damage", ["wrong_excerpt", "wrong_fact", "wrong_lock", "wrong_beat",
                                    "wrong_actor", "wrong_target", "absent", "same_place", "switch", "first"])
def test_source_placement_rejects_wrong_evidence_scope_or_lifecycle(damage):
    case = list(_case())
    source, plan, novel, prior = case
    shot = source["shots"][1]
    event = shot["frames"]["first"]["events"][0]
    evidence = event["placement"]["evidence"][0]
    if damage == "wrong_excerpt":
        evidence["excerpt"] = "伪造内容"
    elif damage == "wrong_fact":
        evidence["fact_id"] = "f01"
    elif damage == "wrong_lock":
        evidence["lock_fact_id"] = "F1"
    elif damage == "wrong_beat":
        evidence["beat_ref"] = 1
    elif damage == "wrong_actor":
        event["actor_id"] = "unregistered"
    elif damage == "wrong_target":
        event["to"]["region_id"] = "wrong"
    elif damage == "absent":
        case[3] = {"state": "absent"}
    elif damage == "same_place":
        case[3] = event["to"]
    elif damage == "switch":
        source["shots"][0]["timeline"] = "illustration"
    elif damage == "first":
        source["shots"][0] = shot
        with pytest.raises(SpatialIrError):
            build_placement_review_packet(source, plan, novel, shot_index=0, event_index=0, before=prior)
        return
    with pytest.raises(SpatialIrError) as exc:
        _packet(case)
    assert exc.value.code == "SOURCE_PLACEMENT_INVALID"


def test_establishment_never_equals_arrival_or_move():
    case = list(_case())
    event = case[0]["shots"][1]["frames"]["first"]["events"][0]
    event["op"] = "establish"
    case[3] = {"state": "unestablished"}
    assert _packet(case)["before"] == {"state": "unestablished"}
    case[3] = {"state": "absent"}
    with pytest.raises(SpatialIrError):
        _packet(case)


def test_positive_independent_response_required_for_exact_packet():
    packet = _packet(_case())
    response = {"packet_sha256": packet["packet_sha256"], "source_establishes_position": True,
                "no_required_transition_omitted": True, "no_fabricated_arrival": True}
    assert verify_placement_review(packet, response)["packet_sha256"] == packet["packet_sha256"]
    for key in response:
        bad = copy.deepcopy(response)
        bad[key] = False
        with pytest.raises(SpatialIrError):
            verify_placement_review(packet, bad)
    with pytest.raises(SpatialIrError):
        verify_placement_review(packet, {"issues": []})


def test_positive_response_cannot_be_reused_after_candidate_changes():
    case = _case()
    packet = _packet(case)
    response = {"packet_sha256": packet["packet_sha256"], "source_establishes_position": True,
                "no_required_transition_omitted": True, "no_fabricated_arrival": True}
    case[0]["shots"][1]["frames"]["first"]["events"][0]["basis"] += "，镜头切换"
    changed = _packet(case)
    assert changed["packet_sha256"] != packet["packet_sha256"]
    with pytest.raises(SpatialIrError):
        verify_placement_review(changed, response)


def test_same_words_in_different_source_occurrence_do_not_authorize_placement():
    case = list(_case())
    source, plan, novel, _ = case
    evidence = source["shots"][1]["frames"]["first"]["events"][0]["placement"]["evidence"][0]
    excerpt = evidence["excerpt"]
    # Same sentence is quoted earlier as habitual exposition. Exact coordinates
    # must remain within the current fact occurrence, not merely equal words.
    new_novel = excerpt + novel
    case[2] = new_novel
    lock = plan["voice_contract"]["lock"]
    lock["source_revision"] = hashlib.sha256(new_novel.encode()).hexdigest()
    for fact in lock["facts"]:
        for row in fact["sources"]:
            row["start"] += len(excerpt)
            row["end"] += len(excerpt)
    plan["lightweight_plan"]["voice_lock_sha256"] = plan_digest(plan["voice_contract"])
    source["plan_sha256"] = plan_digest(plan)
    evidence["start"], evidence["end"] = 0, len(excerpt)
    with pytest.raises(SpatialIrError):
        _packet(case)
    evidence["start"] = new_novel.rindex(excerpt)
    evidence["end"] = evidence["start"] + len(excerpt)
    assert _packet(case)["event"]["placement"]["evidence"][0]["start"] == new_novel.rindex(excerpt)
