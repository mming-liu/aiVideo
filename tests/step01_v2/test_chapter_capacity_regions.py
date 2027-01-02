import hashlib
from copy import deepcopy

import pytest

from shared.plan_cache import plan_digest
from step01_v2.chapter_capacity import (
    bind_capacity_region_review, capacity_issues, region_arrival_issues, verify_capacity_proof,
)
from step01_v2.compiler import SpatialIrError, vehicle_region_capacity_floor


def _fixture():
    e1 = "甲在小舟船头，乙在船舱。"
    e2 = "丙跳上小舟船梢。"
    novel = e1 + e2
    plan = {"lightweight_plan": {"novel_digest": hashlib.sha256(novel.encode()).hexdigest()},
            "voice_contract": {"lock": {"facts": [{"uid": "F1", "sources": [{"start": 0, "end": len(novel)}]}]}}}
    schedule = {"episode_count": 2, "v2": {"plan": plan, "plan_sha256": plan_digest(plan)},
                "episodes": [{"episode_index": 1, "beats": [{"uid": "b1", "evidence": e1}]},
                             {"episode_index": 2, "beats": [{"uid": "b2", "evidence": e2}]}]}
    row = {"asset_name": "小舟", "asset_aliases": [], "peak_actor_labels": ["甲", "乙", "丙"],
           "episode_indices": [1, 2], "source_refs": ["F1.e1"], "required_regions": [
               {"role": "船头", "episode_indices": [1], "source_refs": ["F1.e1"], "arrivals": []},
               {"role": "船舱", "episode_indices": [1], "source_refs": ["F1.e1"], "arrivals": []},
               {"role": "船梢", "episode_indices": [2], "source_refs": ["F1.e1"], "arrivals": [
                   {"episode_index": 2, "beat_uid": "b2", "actor_label": "丙", "source_ref": "F1.e1"}]}]}
    return novel, plan, schedule, {"version": 2, "vehicles": [row]}


def test_chapter_region_proof_covers_later_episode_and_combines_unchanged_floors():
    novel, _, schedule, body = _fixture()
    proof = bind_capacity_region_review(body, schedule, novel, call_id="actual")
    assert verify_capacity_proof(proof, schedule, novel) == proof
    spec = proof["vehicles"][0]
    assert (spec["min_major_m"], spec["min_minor_m"]) == (4.0, 1.8) == vehicle_region_capacity_floor(3)
    assert spec["required_regions"][2]["arrivals"][0]["beat_ref"] == 1
    missing = deepcopy(body); missing["vehicles"][0]["episode_indices"] = [1]
    with pytest.raises(SpatialIrError, match="omitted an episode"):
        bind_capacity_region_review(missing, schedule, novel, call_id="actual")
    false = deepcopy(body); false["vehicles"][0]["required_regions"][2]["arrivals"][0]["actor_label"] = "甲"
    with pytest.raises(SpatialIrError, match="not grounded"):
        bind_capacity_region_review(false, schedule, novel, call_id="actual")
    forged = deepcopy(proof); forged["vehicles"][0]["min_major_m"] = 3.2
    with pytest.raises(SpatialIrError, match="does not match"):
        verify_capacity_proof(forged, schedule, novel)
    src = {"scene_objects": [{"id": "boat", "name": "小舟", "length_m": 4.0, "width_m": 1.8}],
           "spaces": [{"id": "boat_space", "kind": "vehicle", "scene_object": "boat", "regions": [
               {"id": "front", "role": "船头"}, {"id": "inside", "role": "船舱"}, {"id": "rear", "role": "船梢"}]}]}
    assert not capacity_issues(src, proof["vehicles"], 1) and not capacity_issues(src, proof["vehicles"], 2)
    undersized = deepcopy(src); undersized["scene_objects"][0].update(length_m=3.2, width_m=1.5)
    assert any(x["code"] == "CHAPTER_VEHICLE_CAPACITY_CONFLICT" for x in capacity_issues(undersized, proof["vehicles"], 2))
    missing_region = deepcopy(src); missing_region["spaces"][0]["regions"].pop()
    assert any(x["code"] == "CHAPTER_VEHICLE_REGION_UNBOUND" for x in capacity_issues(missing_region, proof["vehicles"], 1))


def test_exact_region_arrival_rejects_wrong_location_or_invisible_figure(tmp_path):
    novel, plan, schedule, body = _fixture()
    proof = bind_capacity_region_review(body, schedule, novel, call_id="actual")
    source = {"actors": [{"id": "actor", "name": "丙"}],
              "scene_objects": [{"id": "boat", "name": "小舟"}],
              "spaces": [{"id": "boat_space", "kind": "vehicle", "scene_object": "boat", "regions": [{"id": "rear", "role": "船梢"}]}],
              "shots": [{"beat_refs": [1], "frames": {"first": {"events": []},
                  "samples": [{"events": [{"op": "move", "actor_id": "actor", "to": {"space_id": "boat_space", "region_id": "rear"}}]}],
                  "last": {"events": []}}}]}
    projected = {"shots": [{"frame_layouts": {"ff": [], "lf": [], "kfs": [[{"name": "丙", "on_screen": True,
                   "support": {"id": "boat_space", "region_id": "rear"}}]]},
                  "director_state_delta": {"changes": [{"frame": "kf0", "kind": "actor_location", "id": "actor",
                   "after": {"space_id": "boat_space", "region_id": "rear"}}]}}]}
    assert region_arrival_issues(source, projected, plan, proof["vehicles"], 2) == []
    wrong = deepcopy(source); wrong["shots"][0]["frames"]["samples"][0]["events"][0]["to"]["region_id"] = "front"
    assert region_arrival_issues(wrong, projected, plan, proof["vehicles"], 2)[0]["code"] == "CHAPTER_REGION_ARRIVAL_MISSING"
    invisible = deepcopy(projected); invisible["shots"][0]["frame_layouts"]["kfs"][0][0]["on_screen"] = False
    assert region_arrival_issues(source, invisible, plan, proof["vehicles"], 2)
    anonymous = deepcopy(source); anonymous["actors"][0]["name"] = "影子"
    anonymous_projection = deepcopy(projected); anonymous_projection["shots"][0]["frame_layouts"]["kfs"][0][0]["name"] = "影子"
    assert region_arrival_issues(anonymous, anonymous_projection, plan, proof["vehicles"], 2)
    audit = {"name": "影子", "beat_refs": [1], "audit_call_id": "actual", "audited_revision": "verified",
             "frozen_beats": [{"beat_ref": 1, "beat": "原文依据：丙跳上小舟船梢。"}]}
    assert not region_arrival_issues(anonymous, anonymous_projection, plan, proof["vehicles"], 2, visual_actor_obligations=[audit])
    assert region_arrival_issues(anonymous, anonymous_projection, plan, proof["vehicles"], 2,
                                 visual_actor_obligations=[{**audit, "beat_refs": [2]}])

    import json
    from step01_v2.chapter_capacity import ARRIVAL_REVIEW_PHASE, ARRIVAL_REVIEW_SCHEMA, ARRIVAL_REVIEW_SYSTEM, _arrival_review_prompt
    anonymous_plan = {**plan, "shot_beats": [{"text": "source-bound beat"}]}
    packets = []
    ledger = tmp_path / "step01_calls.jsonl"
    assert region_arrival_issues(anonymous, anonymous_projection, anonymous_plan, proof["vehicles"], 2,
                                 review_ledger=ledger, review_packets=packets)
    assert len(packets) == 1 and packets[0]["candidates"][0]["actor_id"] == "actor"
    prompt = _arrival_review_prompt(packets[0])
    directory = tmp_path / "step01_call_bodies"
    directory.mkdir()
    body_path = directory / "call1.txt"
    data = json.dumps({"actor_id": "actor"}).encode()
    body_path.write_bytes(data)
    row = {"call_id": "call1", "phase": ARRIVAL_REVIEW_PHASE, "schema": ARRIVAL_REVIEW_SCHEMA, "ok": True,
           "archived": True, "truncated": False, "finish_reason": "stop", "response_path": str(body_path),
           "response_bytes": len(data), "response_sha1": hashlib.sha1(data).hexdigest(),
           "prompt_sha256": hashlib.sha256(("system:" + ARRIVAL_REVIEW_SYSTEM + "\nuser:" + prompt).encode()).hexdigest()}
    ledger.write_text(json.dumps(row), encoding="utf8")
    assert not region_arrival_issues(anonymous, anonymous_projection, anonymous_plan, proof["vehicles"], 2, review_ledger=ledger)
    changed = {**anonymous_plan, "shot_beats": [{"text": "different beat"}]}
    assert region_arrival_issues(anonymous, anonymous_projection, changed, proof["vehicles"], 2, review_ledger=ledger)
    assert region_arrival_issues(anonymous, invisible, anonymous_plan, proof["vehicles"], 2, review_ledger=ledger)
    body_path.write_bytes(b'{"actor_id":"other"}')
    assert region_arrival_issues(anonymous, anonymous_projection, anonymous_plan, proof["vehicles"], 2, review_ledger=ledger)


def test_asset_bank_independent_declared_dimensions():
    from shared.asset_scale_preflight import check_script_asset_scale_consistency
    script = {"scene_objects": {"boat": {"length_m": 4.0, "width_m": 1.8,
                                          "consistent_terms": ["small boat"]}}, "shots": []}
    matching = {"props": {"small boat": {"length_m": 4.0, "width_m": 1.8}}}
    conflicting = {"props": {"small boat": {"length_m": 5.0, "width_m": 1.3}}}
    assert not any(i["code"] == "asset_bank_dim_conflict" for i in
                   check_script_asset_scale_consistency(script, props_bank=matching)["issues"])
    report = check_script_asset_scale_consistency(script, props_bank=conflicting)
    assert not report["ok"]
    assert ({i["field"] for i in report["issues"] if i["code"] == "asset_bank_dim_conflict"}
           == {"scene_objects.boat.length_m", "scene_objects.boat.width_m"})


def test_unique_reviewed_vehicle_interior_binds_existing_physical_region():
    from copy import deepcopy
    from step01_v2.chapter_capacity import capacity_issues, resolve_vehicle_region
    asset = {"id": "vehicle", "name": "厢车", "subtype": "四轮厢车", "length_m": 3, "width_m": 1.6}
    space = {"id": "space", "kind": "vehicle", "scene_object": "vehicle", "regions": [{"id": "cabin", "role": "车厢"}, {"id": "step", "role": "踏板"}]}
    req = {"role": "厢车内", "episode_indices": [2], "evidence": [{"excerpt": "他现在正躺在后院厢车内。"}], "arrivals": []}
    vehicle = {"asset_name": "厢车", "asset_aliases": ["车子"], "episode_indices": [2], "required_regions": [req], "peak_actor_labels": ["甲"], "min_major_m": 0, "min_minor_m": 0}
    assert resolve_vehicle_region(vehicle, req, asset, space)["id"] == "cabin"
    assert not capacity_issues({"scene_objects": [asset], "spaces": [space]}, [vehicle], 2)
    for role in ("车子里", "厢车中"):
        other = {**req, "role": role, "evidence": [{"excerpt": "甲正坐在" + role + "。"}]}
        assert resolve_vehicle_region(vehicle, other, asset, space)["id"] == "cabin"
    wrong = ({**req, "role": "厢车旁"}, {**req, "role": "车里"},
             {**req, "evidence": [{"excerpt": "甲并不在厢车内。"}]},
             {**req, "evidence": [{"excerpt": "若藏在厢车内。"}]},
             {**req, "evidence": [{"excerpt": "甲看到一辆厢车。"}]},
             {**req, "evidence": [{"excerpt": "甲在厢车内部的暗格里。"}]},
             {**req, "evidence": [{"excerpt": "甲没在厢车内。"}]})
    for bad in wrong:
        assert resolve_vehicle_region(vehicle, bad, asset, space) is None
    for extra in ({"id": "also", "role": "车厢"}, {"id": "rear", "role": "后舱"}, {"id": "other", "role": "驾驶室"}):
        ambiguous = deepcopy(space);ambiguous["regions"].append(extra)
        assert resolve_vehicle_region(vehicle, req, asset, ambiguous) is None
    no_cabin = {**space, "regions": [space["regions"][1]]}
    assert resolve_vehicle_region(vehicle, req, asset, no_cabin) is None
    assert resolve_vehicle_region(vehicle, req, asset, {**space, "scene_object": "different"}) is None
    exact = {**req, "role": "车厢"};assert resolve_vehicle_region(vehicle, exact, asset, space)["id"] == "cabin"
    two_required = {**vehicle, "required_regions": [req, exact]}
    assert any(x["code"] == "CHAPTER_VEHICLE_REGION_UNBOUND" for x in capacity_issues({"scene_objects": [asset], "spaces": [space]}, [two_required], 2))
    too_small = {**vehicle, "min_major_m": 4, "min_minor_m": 1.8}
    assert any(x["code"] == "CHAPTER_VEHICLE_CAPACITY_CONFLICT" for x in capacity_issues({"scene_objects": [asset], "spaces": [space]}, [too_small], 2))


def test_alias_arrival_uses_same_unique_inherited_region_id():
    _, plan, _, _ = _fixture()
    vehicle = {"asset_name": "厢车", "asset_aliases": [], "episode_indices": [2], "peak_actor_labels": ["丙"],
               "min_major_m": 0, "min_minor_m": 0, "required_regions": [{"role": "厢车中", "episode_indices": [2],
               "evidence": [{"excerpt": "丙进入厢车中。"}], "arrivals": [{"episode_index": 2, "beat_ref": 1,
               "actor_label": "丙", "beat_uid": "b2", "source_ref": "F1.e1", "beat_evidence": "丙进入厢车中。"}]}]}
    source = {"actors": [{"id": "actor", "name": "丙"}], "scene_objects": [{"id": "cart", "name": "厢车", "length_m": 3, "width_m": 1.6}],
              "spaces": [{"id": "cart_space", "kind": "vehicle", "scene_object": "cart", "regions": [{"id": "inside", "role": "车厢"}, {"id": "step", "role": "踏板"}]}],
              "shots": [{"beat_refs": [1], "frames": {"first": {"events": []}, "samples": [{"events": [{"op": "move", "actor_id": "actor", "to": {"space_id": "cart_space", "region_id": "inside"}}]}], "last": {"events": []}}}]}
    projected = {"shots": [{"frame_layouts": {"ff": [], "lf": [], "kfs": [[{"name": "丙", "on_screen": True, "support": {"id": "cart_space", "region_id": "inside"}}]]},
                           "director_state_delta": {"changes": [{"frame": "kf0", "kind": "actor_location", "id": "actor", "after": {"space_id": "cart_space", "region_id": "inside"}}]}}]}
    assert not capacity_issues(source, [vehicle], 2)
    assert not region_arrival_issues(source, projected, plan, [vehicle], 2)
    wrong = deepcopy(source);wrong["shots"][0]["frames"]["samples"][0]["events"][0]["to"]["region_id"] = "step"
    assert region_arrival_issues(wrong, projected, plan, [vehicle], 2)[0]["code"] == "CHAPTER_REGION_ARRIVAL_MISSING"


def test_capacity_asset_resolver_requires_exact_review_or_verified_inherited_identity():
    from step01_v2.chapter_capacity import resolve_capacity_asset

    asset = {"id": "v1", "name": "小艇", "category": "载具", "subtype": "敞口小艇",
             "length_m": 4.0, "width_m": 1.8}
    space = {"id": "s1", "kind": "vehicle", "scene_object": "v1"}
    requirement = {"asset_name": "艇", "asset_aliases": []}
    assert resolve_capacity_asset([asset], [space], requirement) is None
    assert resolve_capacity_asset([asset], [space], {**requirement, "asset_aliases": ["小艇"]}) == asset
    binding = {"asset_id": "v1", "canonical_name": "小艇", "asset_sha256": plan_digest(asset), "space_id": "s1"}
    verified = {**requirement, "inherited_asset_binding": binding, "episode_indices": [1],
                "min_major_m": 2.6, "min_minor_m": 1.4, "required_regions": [], "peak_actor_labels": ["甲", "乙"]}
    assert resolve_capacity_asset([asset], [space], verified) == asset
    assert not capacity_issues({"scene_objects": [asset], "spaces": [space]}, [verified], 1)
    for wrong in ({**asset, "name": "艇"}, {**asset, "id": "v2"}, {**asset, "width_m": 1.1}):
        assert resolve_capacity_asset([wrong], [space], verified) is None
    assert resolve_capacity_asset([asset], [{**space, "id": "other"}], verified) is None
    another = {**asset, "id": "v2", "name": "艇"}
    other_space = {**space, "id": "s2", "scene_object": "v2"}
    assert resolve_capacity_asset([asset, another], [space, other_space], verified) is None
    assert resolve_capacity_asset([asset, another], [space, other_space],
                                  {**requirement, "asset_aliases": ["小艇"]}) is None


def test_capacity_alias_review_keeps_multiple_corrobating_anchors_but_rejects_ambiguity(monkeypatch):
    from step01_v2 import chapter_capacity as cc

    def context(directory, schedule, proof, row):
        return {"asset_id": row["asset_id"], "canonical_name": "小艇", "asset_sha256": "identity"}

    monkeypatch.setattr(cc, "_capacity_alias_verified_context", context)
    schedule = {"v2": {"plan_sha256": "p"}}
    capacity = {"proof_sha256": "c", "source_sha256": "s"}
    one = {"asset_name": "艇", "asset_id": "v1", "source_ref": "F.e1",
           "history_relative_dir": "chapter_001/ep_01", "history_beat_ref": 1}
    two = {**one, "history_beat_ref": 2}
    proof = cc.bind_capacity_asset_alias_review(
        {"bindings": [one, two]}, None, schedule, capacity, call_id="review")
    assert len(proof["bindings"]) == 2
    for other in (one, {**two, "asset_id": "v2"}, {**two, "asset_name": "船"}):
        with pytest.raises(SpatialIrError, match="Duplicate evidence or conflicting"):
            cc.bind_capacity_asset_alias_review({"bindings": [one, other]}, None, schedule, capacity, call_id="review")


def test_scoped_reveal_requires_archive_and_prevents_duplicate_registry(tmp_path):
    import json
    from step01_v2.actor_identity import bind_identity_review
    from step01_v2.chapter_capacity import (REVEAL_PHASE, REVEAL_SCHEMA, REVEAL_SYSTEM,
        _reveal_packet, _reveal_prompt, capacity_with_scoped_reveals)
    first = "岸边某人跃上舟尾。"
    reveal = "跃舟之人正是人物甲。"
    nickname = "人物甲又名甲郎。"
    novel = first + reveal + nickname
    digest = hashlib.sha256(novel.encode()).hexdigest()
    voice = {"lock": {"source_revision": digest, "facts": [{"uid": "F1", "sources": [{"start": 0, "end": len(novel)}]}]},
             "stage1": {"characters": ["人物甲"]}}
    plan = {"voice_contract": voice, "lightweight_plan": {"route": "two_stage_v2", "voice_lock_sha256": plan_digest(voice)},
            "shot_beats": [first, reveal, nickname], "episode_context": {"episode_index": 2},
            "voice_units": [{"unit_uid": "D1", "speaker": "岸边某人", "echo_text": "问话"}]}
    proof = bind_identity_review({"groups": [{"canonical": "人物甲", "aliases": ["甲郎"],
                                               "source_excerpts": [reveal, nickname]}]}, call_id="prior", plan=plan, novel_text=novel)
    arrival = {"episode_index": 2, "beat_uid": "b1", "actor_label": "某人", "source_ref": "F1.e1", "beat_ref": 1,
               "beat_evidence": first}
    reqs = [{"asset_name": "舟", "asset_aliases": [], "episode_indices": [2], "min_major_m": 1, "min_minor_m": 1,
             "required_regions": [{"role": "舟尾", "arrivals": [arrival]}]}]
    loc = {"space_id": "boat_space", "region_id": "rear"}
    source = {"actors": [{"id": "actor", "name": "人物甲"}], "actor_identity_contract": proof,
              "scene_objects": [{"id": "boat", "name": "舟", "length_m": 4, "width_m": 2}],
              "spaces": [{"id": "boat_space", "kind": "vehicle", "scene_object": "boat", "regions": [{"id": "rear", "role": "舟尾"}]}],
              "shots": [{"beat_refs": [1], "frames": {"first": {"events": []}, "samples": [{"events": [{"op": "move", "actor_id": "actor", "to": loc}]}],
                                                         "last": {"events": []}}}]}
    projected = {"shots": [{"frame_layouts": {"ff": [], "lf": [], "kfs": [[{"name": "人物甲", "on_screen": True,
                  "support": {"id": "boat_space", "region_id": "rear"}}]]}, "director_state_delta": {"changes": [
                  {"frame": "kf0", "kind": "actor_location", "id": "actor", "after": loc}]}}]}
    ledger = tmp_path / "step01_calls.jsonl"
    packet = _reveal_packet(plan, proof, arrival, 2)
    assert packet and packet["neighbor_beats"][1]["beat"] == reveal
    assert region_arrival_issues(source, projected, plan, reqs, 2, review_ledger=ledger)
    body_dir = tmp_path / "step01_call_bodies"
    body_dir.mkdir()
    body_path = body_dir / "c1.txt"
    def save(alias):
        raw = json.dumps({"canonical": "人物甲", "registry_alias": alias}, ensure_ascii=False).encode("utf8")
        body_path.write_bytes(raw)
        row = {"call_id": "c1", "schema": REVEAL_SCHEMA, "phase": REVEAL_PHASE, "ok": True, "archived": True,
               "truncated": False, "finish_reason": "stop", "response_path": str(body_path), "response_bytes": len(raw),
               "response_sha1": hashlib.sha1(raw).hexdigest(), "prompt_sha256": hashlib.sha256(
                   ("system:" + REVEAL_SYSTEM + "\nuser:" + _reveal_prompt(packet)).encode("utf8")).hexdigest()}
        ledger.write_text(json.dumps(row), encoding="utf8")
    save("某人")
    assert region_arrival_issues(source, projected, plan, reqs, 2, review_ledger=ledger)
    save("岸边某人")
    bound = capacity_with_scoped_reveals(reqs, plan, proof, 2, ledger)
    assert bound[0]["required_regions"][0]["arrivals"][0]["scoped_identity_binding"]["canonical"] == "人物甲"
    from step01_v2.actor_identity import actor_identity_lookup, bind_scoped_identity_proof, verify_identity_proof
    scoped = bind_scoped_identity_proof(proof, plan, bound, 2)
    assert scoped["base_proof"] == proof and scoped["bindings"][0]["voice_units"] == plan["voice_units"]
    assert "岸边某人" not in actor_identity_lookup(source["actors"], plan, proof)[0]
    assert actor_identity_lookup(source["actors"], plan, scoped)[0]["岸边某人"] == "actor"
    with pytest.raises(SpatialIrError, match="different episode plan"):
        verify_identity_proof(scoped, {**plan, "episode_context": {"episode_index": 3}})
    with pytest.raises(SpatialIrError, match="registered twice"):
        actor_identity_lookup([*source["actors"], {"id": "second", "name": "岸边某人"}], plan, scoped)
    assert not region_arrival_issues(source, projected, plan, reqs, 2, review_ledger=ledger)
    dup = deepcopy(source); dup["actors"].append({"id": "anonymous", "name": "岸边某人"})
    assert any(f["code"] == "CHAPTER_REGION_ACTOR_DUPLICATE" for f in capacity_issues(dup, bound, 2))
    changed = {**plan, "shot_beats": [first, "不同的揭示", nickname]}
    assert region_arrival_issues(source, projected, changed, reqs, 2, review_ledger=ledger)
    assert not capacity_with_scoped_reveals(reqs, plan, proof, 1, ledger)[0]["required_regions"][0]["arrivals"][0].get("scoped_identity_binding")
