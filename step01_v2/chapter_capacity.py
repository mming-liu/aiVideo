"""Chapter-scoped physical vehicle capacity, distinct from formal asset identity.

A semantic review supplies evidence-bound simultaneous occupancy, while the
same compiler floor remains the authority. Never change inherited dimensions.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from shared.plan_cache import plan_digest
from .actor_identity import identity_evidence_catalog
from .compiler import SpatialIrError, vehicle_actor_capacity_floor, vehicle_region_capacity_floor

SCHEMA = "step01.chapter_capacity.v1"
REGION_SCHEMA = "step01.chapter_capacity.v2"


def _fail(message):
    raise SpatialIrError("CHAPTER_CAPACITY_PROOF_INVALID", "chapter_capacity", message)


def vehicle_floor(peak_count):
    if type(peak_count) is not int or not 2 <= peak_count <= 50:
        _fail("Vehicle capacity must have at least two distinct simultaneous occupants")
    return vehicle_actor_capacity_floor(peak_count)


def bind_capacity_review(response, schedule, novel, *, call_id, actor_proof=None, replay_witness=None):
    if not isinstance(response, dict) or response.keys() != {"vehicles"} or not isinstance(response["vehicles"], list):
        _fail("Capacity review must return vehicles array")
    plan = schedule["v2"]["plan"]
    if (plan_digest(plan) != schedule["v2"]["plan_sha256"]
            or hashlib.sha256(novel.encode("utf-8")).hexdigest() != plan["lightweight_plan"]["novel_digest"]):
        _fail("Capacity evidence is not bound to the exact admitted chapter")
    catalog = identity_evidence_catalog(plan, novel)
    canonical = {}
    for group in (actor_proof or {}).get("groups", []):
        for name in (group["canonical"], *group["aliases"]):
            canonical[name] = group["canonical"]
    vehicles = []
    names = set()
    for row in response["vehicles"]:
        if not isinstance(row, dict) or row.keys() != {"asset_name", "peak_actor_labels", "episode_indices", "source_refs"}:
            _fail("Capacity review vehicle shape invalid")
        name, actors, indices, refs = (row[k] for k in ("asset_name", "peak_actor_labels", "episode_indices", "source_refs"))
        if (not isinstance(name, str) or not name.strip() or len(name) > 128 or name in names
                or not isinstance(actors, list) or not all(isinstance(a, str) and a.strip() for a in actors)
                or len({canonical.get(a, a) for a in actors}) != len(actors)
                or not isinstance(indices, list) or not indices
                or any(type(i) is not int or not 1 <= i <= schedule["episode_count"] for i in indices)
                or len(indices) != len(set(indices))
                or not isinstance(refs, list) or not refs
                or not all(isinstance(ref, str) and ref in catalog for ref in refs)):
            _fail("Capacity review labels, episode scope or exact evidence references invalid")
        evidence = [catalog[ref] for ref in dict.fromkeys(refs)]
        if not any(name in q["excerpt"] for q in evidence):
            _fail("Narrative vehicle label is not exactly grounded in selected source")
        names.add(name)
        major, minor = vehicle_floor(len(actors))
        vehicles.append({"asset_name": name, "peak_actor_labels": actors, "episode_indices": sorted(indices),
                         "source_refs": list(dict.fromkeys(refs)), "evidence": evidence,
                         "min_major_m": major, "min_minor_m": minor})
    if replay_witness is not None:
        if (not isinstance(replay_witness, dict)
                or replay_witness.keys() != {"source_ir_sha256", "asset_id", "space_id", "peak_actor_ids", "frames"}
                or not isinstance(replay_witness["source_ir_sha256"], str)
                or len(replay_witness["source_ir_sha256"]) != 64
                or not isinstance(replay_witness["peak_actor_ids"], list)
                or len(vehicles) != 1 or len(set(replay_witness["peak_actor_ids"])) != len(vehicles[0]["peak_actor_labels"])
                or not isinstance(replay_witness["frames"], list) or not replay_witness["frames"]):
            _fail("Replay capacity witness is incomplete")
    body = {"schema": SCHEMA, "plan_sha256": schedule["v2"]["plan_sha256"],
            "source_sha256": plan["lightweight_plan"]["novel_digest"], "review_call_id": call_id,
            "evidence_kind": "compiler_replay" if replay_witness is not None else "semantic_review",
            "replay_witness": replay_witness, "vehicles": vehicles}
    if not isinstance(call_id, str) or not call_id:
        _fail("Missing actual capacity evidence call ID")
    return {**body, "proof_sha256": plan_digest(body)}


def bind_capacity_region_review(response, schedule, novel, *, call_id, actor_proof=None):
    """Freeze chapter-wide physical regions, dimensions and source-bound arrivals."""
    if (not isinstance(response, dict) or response.keys() != {"version", "vehicles"}
            or response["version"] != 2 or not isinstance(response["vehicles"], list)
            or not isinstance(call_id, str) or not call_id):
        _fail("Invalid v2 capacity and region review envelope")
    plan = schedule["v2"]["plan"]
    if (plan_digest(plan) != schedule["v2"]["plan_sha256"]
            or hashlib.sha256(novel.encode("utf-8")).hexdigest() != plan["lightweight_plan"]["novel_digest"]):
        _fail("Capacity region review is not bound to the exact admitted chapter")
    catalog = identity_evidence_catalog(plan, novel)
    canonical = {name: group["canonical"] for group in (actor_proof or {}).get("groups", [])
                 for name in (group["canonical"], *group["aliases"])}
    episode_rows = {e["episode_index"]: e for e in schedule["episodes"]}
    seen_names, vehicles = set(), []

    def labels(values, *, maximum=50):
        return (isinstance(values, list) and len(values) <= maximum
                and all(isinstance(v, str) and v.strip() == v and 0 < len(v) <= 128 for v in values)
                and len(set(values)) == len(values))

    def refs(values):
        return labels(values, maximum=128) and bool(values) and all(v in catalog for v in values)

    def indices(values):
        return (isinstance(values, list) and bool(values) and all(type(i) is int and i in episode_rows for i in values)
                and len(set(values)) == len(values))

    def lexical_episodes(terms):
        return {i for i, ep in episode_rows.items()
                if any(term in str(beat.get("evidence") or "") for beat in ep.get("beats", []) for term in terms)}

    for row in response["vehicles"]:
        expected = {"asset_name", "asset_aliases", "peak_actor_labels", "episode_indices", "source_refs", "required_regions"}
        if not isinstance(row, dict) or row.keys() != expected:
            _fail("Malformed v2 vehicle requirement")
        name, aliases, actors, eps, rr, regions = (row[k] for k in (
            "asset_name", "asset_aliases", "peak_actor_labels", "episode_indices", "source_refs", "required_regions"))
        if (not labels([name]) or not labels(aliases) or name in aliases or seen_names & {name, *aliases}
                or not labels(actors) or len({canonical.get(a, a) for a in actors}) != len(actors)
                or not indices(eps) or not refs(rr) or not isinstance(regions, list) or len(regions) > 16):
            _fail("Invalid vehicle identity, occupancy, coverage or source evidence")
        terms = [name, *aliases]
        evidence = [catalog[x] for x in rr]
        if any(not any(term in q["excerpt"] for q in evidence) for term in terms):
            _fail("Vehicle aliases lack exact source evidence")
        if not lexical_episodes(terms) <= set(eps):
            _fail("Vehicle review omitted an episode containing exact narrative vehicle evidence")
        roles, role_rows = set(), []
        for reg in regions:
            if not isinstance(reg, dict) or reg.keys() != {"role", "episode_indices", "source_refs", "arrivals"}:
                _fail("Invalid functional-region requirement")
            role, re, rf, arrivals = (reg[k] for k in ("role", "episode_indices", "source_refs", "arrivals"))
            if (not labels([role]) or role in roles or not indices(re) or not set(re) <= set(eps)
                    or not refs(rf) or not any(role in catalog[x]["excerpt"] for x in rf)
                    or not isinstance(arrivals, list) or len(arrivals) > 64):
                _fail("Unbound or duplicate functional region role")
            if not (lexical_episodes([role]) & set(eps)) <= set(re):
                _fail("Functional region review omitted an episode with exact role evidence")
            bound_arrivals, seen_arrivals = [], set()
            for ar in arrivals:
                if not isinstance(ar, dict) or ar.keys() != {"episode_index", "beat_uid", "actor_label", "source_ref"}:
                    _fail("Malformed required vehicle-region arrival")
                ei, uid, actor, ref = (ar[k] for k in ("episode_index", "beat_uid", "actor_label", "source_ref"))
                if (type(ei) is not int or ei not in re or not labels([uid, actor]) or ref not in rf
                        or (ei, uid, canonical.get(actor, actor)) in seen_arrivals):
                    _fail("Invalid or duplicate region arrival")
                matches = [(j + 1, beat) for j, beat in enumerate(episode_rows[ei].get("beats", [])) if beat.get("uid") == uid]
                if len(matches) != 1:
                    _fail("Region arrival must bind to one exact episode beat")
                beat_ref, beat = matches[0]
                source_excerpt = str(beat.get("evidence") or "")
                actor_names = {actor, *(a for a, c in canonical.items() if c == canonical.get(actor, actor))}
                if (role not in source_excerpt or role not in catalog[ref]["excerpt"]
                        or not any(a in source_excerpt for a in actor_names)):
                    _fail("Region arrival role and actor are not grounded in the exact beat")
                seen_arrivals.add((ei, uid, canonical.get(actor, actor)))
                bound_arrivals.append({**ar, "beat_ref": beat_ref, "beat_evidence": source_excerpt})
            roles.add(role)
            role_rows.append({"role": role, "episode_indices": sorted(re), "source_refs": rf,
                              "evidence": [catalog[x] for x in rf], "arrivals": bound_arrivals})
        if not actors and not role_rows:
            _fail("Vehicle review must identify an occupant or functional region")
        seen_names.update(terms)
        actor_floor = vehicle_actor_capacity_floor(len(actors))
        region_floor = vehicle_region_capacity_floor(len(role_rows))
        vehicles.append({"asset_name": name, "asset_aliases": aliases, "peak_actor_labels": actors,
                         "episode_indices": sorted(eps), "source_refs": rr, "evidence": evidence,
                         "required_regions": role_rows, "min_major_m": max(actor_floor[0], region_floor[0]),
                         "min_minor_m": max(actor_floor[1], region_floor[1])})
    body = {"schema": REGION_SCHEMA, "plan_sha256": schedule["v2"]["plan_sha256"],
            "source_sha256": plan["lightweight_plan"]["novel_digest"], "review_call_id": call_id,
            "evidence_kind": "semantic_region_review", "replay_witness": None, "vehicles": vehicles}
    return {**body, "proof_sha256": plan_digest(body)}


def capacity_path(directory, schedule):
    return Path(directory) / f"director_chapter_capacity_{schedule['v2']['plan_sha256']}.json"


def verify_capacity_proof(proof, schedule, novel, actor_proof=None):
    # Rebuild the numerical minima and exact evidence from immutable inputs.
    if not isinstance(proof, dict) or proof.keys() != {"schema", "plan_sha256", "source_sha256",
                                                     "review_call_id", "evidence_kind", "replay_witness",
                                                     "vehicles", "proof_sha256"}:
        _fail("Invalid capacity certificate")
    if proof.get("schema") == REGION_SCHEMA:
        try:
            rows = []
            for row in proof["vehicles"]:
                rec = {k: row[k] for k in ("asset_name", "asset_aliases", "peak_actor_labels", "episode_indices", "source_refs")}
                rec["required_regions"] = [{**{k: reg[k] for k in ("role", "episode_indices", "source_refs")},
                    "arrivals": [{k: ar[k] for k in ("episode_index", "beat_uid", "actor_label", "source_ref")}
                                 for ar in reg["arrivals"]]} for reg in row["required_regions"]]
                rows.append(rec)
            rebuilt = bind_capacity_region_review({"version": 2, "vehicles": rows}, schedule, novel,
                                                  call_id=proof["review_call_id"], actor_proof=actor_proof)
        except (TypeError, KeyError) as exc:
            raise SpatialIrError("CHAPTER_CAPACITY_PROOF_INVALID", "chapter_capacity", "Invalid region certificate") from exc
        if rebuilt != proof:
            _fail("Capacity region certificate does not match frozen source, episode beats and compiler floors")
        return rebuilt
    try:
        payload = {"vehicles": [{k: row[k] for k in
                   ("asset_name", "peak_actor_labels", "episode_indices", "source_refs")} for row in proof["vehicles"]]}
    except (TypeError, KeyError) as exc:
        raise SpatialIrError("CHAPTER_CAPACITY_PROOF_INVALID", "chapter_capacity", "Invalid vehicle list") from exc
    rebuilt = bind_capacity_review(payload, schedule, novel, call_id=proof["review_call_id"], actor_proof=actor_proof,
                                   replay_witness=proof["replay_witness"])
    if rebuilt != proof:
        _fail("Capacity certificate does not match the exact plan, source evidence and compiler floor")
    return rebuilt


def review_chapter_capacity(schedule, novel, budget, actor_proof=None):
    from _text_gen import TextGenerationRequest, create_service
    from shared.call_ledger import call_phase
    plan = schedule["v2"]["plan"]
    if (plan_digest(plan) != schedule["v2"]["plan_sha256"]
            or hashlib.sha256(novel.encode("utf-8")).hexdigest() != plan["lightweight_plan"]["novel_digest"]):
        _fail("Capacity evidence is not bound to the exact admitted chapter")
    catalog = identity_evidence_catalog(plan, novel)
    packet = {"episodes": [{"episode": row["episode_index"], "events": row["events"],
                            "beats": [{"uid": b["uid"], "evidence": b["evidence"], "text": b["text"]} for b in row["beats"]]}
                           for row in schedule["episodes"]],
              "approved_actor_aliases": (actor_proof or {}).get("groups", []),
              "source_catalog": {ref: row["excerpt"] for ref, row in catalog.items()}}
    string = {"type": "string"}
    strings = {"type": "array", "items": string}
    integers = {"type": "array", "items": {"type": "integer"}}
    def object_schema(properties):
        return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}
    region_schema = object_schema({"role": string, "episode_indices": integers, "source_refs": strings,
        "arrivals": {"type": "array", "items": object_schema({"episode_index": {"type": "integer"},
            "beat_uid": string, "actor_label": string, "source_ref": string})}})
    vehicle_schema = object_schema({"asset_name": string, "asset_aliases": strings, "peak_actor_labels": strings,
        "episode_indices": integers, "source_refs": strings, "required_regions": {"type": "array", "items": region_schema}})
    schema = {"name": "director_chapter_capacity_region_review", "strict": True, "schema": object_schema({
        "version": {"type": "integer", "enum": [2]}, "vehicles": {"type": "array", "items": vehicle_schema}})}
    prompt = (
        "独立核验整章内实际出镜的非生命交通载具的物理容量和明确功能分区（活体坐骑属于角色/支撑，不是车辆资产）。计同一时刻真实物理占用（遗体也占空间），"
        "不把画外旁白、画像、岸上人物算入、不把别名当第二人。对同一载具列所有实际出现的集，包括之后仍复用的集，"
        "资产称谓和别名必须是 selected source_catalog 中逐字出现的真实同一载具称谓，勿推断正式素材ID。"
        "required_regions 列原文确需独立表达的空间位置/功能区，不是装饰性虚构分区；同一区的同义词合并为一个精确原文 role。"
        "不同端部或室内外若承担不同落脚、移动、物件位置，不得合并；同一区域中的甲板、边沿、栏杆及其他附属部件，"
        "只是借力/扶靠等局部构造时不要另列独立区域。role必须逐字出现于所选原文。"
        "每个 region 的 episode_indices 完整列该明确位置实际出现的集；arrivals 只列原文明确发生的入场/移动到该区的演员，"
        "不把本就坐在/站在/被描述在该区误记为入场。每条 arrival 给出分集编号、"
        "beat_uid 及 source_ref，actor_label 必须来自该冻结节拍原文或已批准别名。每项引用原文编号，程序取真实文字校验。"
        "程序取人数和必要分区既有物理下限的最大值；你只确认事实，不修改计划，不自行改剧情。"
        "每个明确出现的载具至少列一项记录，即使只有一名乘员；没有载具时 vehicles 为空。"
        "严格 JSON，仅允许顶层 version 和 vehicles。字段名/数组嵌套必须按以下示例逐一照用；示例非本章事实，编号从实际目录选择。"
        '\n{"version":2,"vehicles":[{"asset_name":"小艇","asset_aliases":[],"peak_actor_labels":["某甲","某乙"],'
        '"episode_indices":[1,2],"source_refs":["F1.e1","F2.e2"],"required_regions":[{"role":"艇头",'
        '"episode_indices":[1],"source_refs":["F1.e1"],"arrivals":[]},{"role":"艇尾","episode_indices":[2],'
        '"source_refs":["F2.e2"],"arrivals":[{"episode_index":2,"beat_uid":"b02","actor_label":"某乙",'
        '"source_ref":"F2.e2"}]}]}]}\n'
        "注意 arrivals 属于各自 required_regions 内部，不是车辆的顶层字段；asset_name（不是 vehicle_label）、"
        "asset_aliases、peak_actor_labels、source_refs 都必填。没有已确认依据的数组用 []，不要自创新字段。\n"
        + json.dumps(packet, ensure_ascii=False) + "\n完整原文：\n" + novel)
    service = create_service()
    feedback = ""
    for attempt in range(2):
        budget.record_logical("capacity_review")
        budget.consume("capacity_review")
        with call_phase("step01_v2_capacity_review"):
            result = service.generate(TextGenerationRequest(system_prompt="你是独立原文物理容量复核者，只输出指定JSON。",
                user_prompt=prompt + feedback, json_schema=schema, max_tokens=8000,
                timeout_sec=180, temperature=0.1, reasoning_effort="low"))
        try:
            if not result.success or result.truncated or not result.call_id:
                _fail("Incomplete real capacity review")
            try:
                answer = json.loads(result.text)
            except (TypeError, ValueError):
                _fail("Malformed capacity review JSON")
            return bind_capacity_region_review(answer, schedule, novel, call_id=result.call_id, actor_proof=actor_proof)
        except SpatialIrError as exc:
            if attempt or not budget.has_remaining():
                raise
            feedback = "\n上一回执拒收：" + str(exc) + "。请按照实际编号、原文确切证据与JSON字段重新核核，勿臆测。"


def ensure_capacity_review(directory, schedule, novel, budget, actor_proof=None):
    from shared.json_io import atomic_dump_json
    path = capacity_path(directory, schedule)
    if path.is_file():
        proof = verify_capacity_proof(json.loads(path.read_text(encoding="utf-8")), schedule, novel, actor_proof)
        if proof.get("schema") != REGION_SCHEMA:
            _fail("Legacy occupancy-only certificate lacks complete chapter region requirements; preserve prior commits and review a new isolated chain")
        return proof
    proof = review_chapter_capacity(schedule, novel, budget, actor_proof)
    atomic_dump_json(path, proof, ensure_ascii=False, indent=2)
    return proof


def resolve_vehicle_region(vehicle, required, asset, space):
    """Resolve an already-reviewed region to one existing physical ID.

    Exact labels always win and duplicates fail. Only a bounded generic
    vehicle-interior locative may use an existing, unique cabin. Never rename
    inherited geometry, add a region, or interpret a specialized subregion.
    """
    role = required.get("role")
    regions = space.get("regions") or []
    if (asset.get("name") != vehicle.get("asset_name") or space.get("scene_object") != asset.get("id")
            or space.get("kind") not in (None, "vehicle")):
        return None
    exact = [r for r in regions if r.get("role") == role]
    if exact:
        return exact[0] if len(exact) == 1 else None
    if space.get("kind") != "vehicle":
        return None
    names = [vehicle.get("asset_name"), *(vehicle.get("asset_aliases") or [])]
    locatives = {name + suffix for name in names if isinstance(name, str) and name
                 for suffix in ("中", "里", "内", "里面", "内部")}
    if role not in locatives:
        return None
    # Require actual positive locative evidence from the already-bound proof.
    # Reject ambiguous/negated/hypothetical fragments; a separate exact role
    # remains legal through the exact branch, not this inference.
    def witnessed(excerpt):
        for locative in locatives:
            pos = excerpt.find(locative)
            while pos >= 0:
                left = excerpt[:pos]
                for sep in ("。", "！", "？", "；", "，", "、", "：", "\n"):
                    left = left.rsplit(sep, 1)[-1]
                tail = excerpt[pos + len(locative):]
                if (len(left) <= 32 and any(cue in left for cue in ("在", "位于", "进入", "进了"))
                        and (not tail or tail[0] in "。！？，；、：\n\r ”’")
                        and not any(cue in left for cue in ("不", "未", "没", "若", "如果", "假如", "假设", "要是", "是否", "可能", "想象"))):
                    return True
                pos = excerpt.find(locative, pos + len(locative))
        return False
    if not any(isinstance(e.get("excerpt"), str) and witnessed(e["excerpt"])
               for e in required.get("evidence", []) if isinstance(e, dict)):
        return None
    physical_label = str(asset.get("name") or "") + str(asset.get("subtype") or "")
    if "车" in physical_label:
        inside = {"车厢", "车舱", "车内", "车中", "车里"}
        exterior = {"车辕", "车架", "车轮", "车顶", "车旁", "车外", "踏板"}
    elif any(word in physical_label for word in ("船", "舟", "艇")):
        inside = {"船舱", "舱内", "舱中", "船舱内", "船舱中"}
        exterior = {"船头", "船尾", "艇头", "艇尾", "舟头", "舟尾", "甲板", "舵位"}
    else:
        return None
    # Unknown or specialized other areas could be a distinct interior; don't
    # silently resolve among cabins/subcompartments or mixed physical roles.
    roles = [r.get("role") for r in regions]
    matches = [r for r in regions if r.get("role") in inside]
    if len(matches) != 1 or any(r not in inside | exterior for r in roles):
        return None
    return matches[0]


def resolve_capacity_asset(assets, spaces, requirement):
    """Exact reviewed label or independently-bound inherited physical identity."""
    if not isinstance(requirement, dict):
        return None
    bound_ids = {s.get("scene_object") for s in spaces if isinstance(s, dict) and s.get("kind") == "vehicle"}
    eligible = [a for a in assets if isinstance(a, dict) and a.get("id") in bound_ids]
    terms = {x for x in (requirement.get("asset_name"), *(requirement.get("asset_aliases") or []))
             if isinstance(x, str) and x}
    exact = [a for a in eligible if a.get("name") in terms]
    binding = requirement.get("inherited_asset_binding")
    if binding is not None:
        if not isinstance(binding, dict):
            return None
        match = [a for a in eligible if a.get("id") == binding.get("asset_id")
                 and a.get("name") == binding.get("canonical_name")
                 and plan_digest(a) == binding.get("asset_sha256")]
        if len(match) != 1 or any(a.get("id") != match[0].get("id") for a in exact):
            return None
        actual_spaces = [s for s in spaces if isinstance(s, dict) and s.get("kind") == "vehicle"
                         and s.get("scene_object") == match[0].get("id")]
        if len(actual_spaces) != 1 or actual_spaces[0].get("id") != binding.get("space_id"):
            return None
        return match[0]
    return exact[0] if len(exact) == 1 else None


def capacity_asset_alias_path(directory, schedule):
    return Path(directory) / f"director_chapter_capacity_aliases_{schedule['v2']['plan_sha256']}.json"


def _capacity_alias_verified_context(directory, schedule, proof, binding):
    """Rebuild exact current/previous committed evidence; no substring identity guess."""
    from step01_script_gen.chapter_handoff import prior_chapter_dir, episode_index_of
    from .production import load_prior_handoff_context
    from .handoff import native_opening_contract

    directory = Path(directory).resolve()
    prior_path = prior_chapter_dir(directory)
    if prior_path is None:
        _fail("Alias binding requires a verified prior chapter")
    prior = load_prior_handoff_context(prior_path)
    prior_revision = schedule["v2"].get("prior_handoff_revision")
    if prior["mode"] != "v2" or not prior_revision or prior["prior_handoff_revision"] != prior_revision:
        _fail("Alias binding prior revision mismatch")
    expected = {"asset_name", "asset_id", "source_ref", "history_relative_dir", "history_beat_ref"}
    if not isinstance(binding, dict) or binding.keys() != expected:
        _fail("Invalid cross-chapter vehicle binding fields")
    rows = [r for r in proof["vehicles"] if r["asset_name"] == binding["asset_name"]]
    if len(rows) != 1 or binding["source_ref"] not in rows[0]["source_refs"]:
        _fail("Alias binding current exact capacity evidence mismatch")
    row = rows[0]
    current_evidence = row["evidence"][row["source_refs"].index(binding["source_ref"])]
    opening = native_opening_contract(prior["handoff"], prior["prior_source"])
    inherited = [a for a in opening["scene_objects"] if a["id"] == binding["asset_id"]]
    if len(inherited) != 1:
        _fail("Alias binding must target one inherited asset")
    asset = inherited[0]
    spaces = [s for s in opening["spaces"] if s.get("kind") == "vehicle"
              and s.get("scene_object") == asset["id"]]
    if len(spaces) != 1:
        _fail("Alias binding requires one inherited vehicle space")
    space = spaces[0]
    relative = Path(binding["history_relative_dir"])
    historical = (directory.parent / relative).resolve()
    if (relative.is_absolute() or len(relative.parts) != 2
            or historical.parent.parent != directory.parent
            or not relative.parts[0].startswith("chapter_")
            or not relative.parts[0][8:].isdigit() or not directory.name.startswith("chapter_")
            or int(relative.parts[0][8:]) >= int(directory.name[8:])):
        _fail("Alias binding historical evidence must be an earlier episode in the same part")
    history_index = episode_index_of(historical)
    if history_index is None:
        _fail("Alias binding historical episode name invalid")
    history = load_prior_handoff_context(historical)
    if history["mode"] != "v2":
        _fail("Alias binding needs a verified historical V2 episode")
    history_source = history["prior_source"]
    if ([a for a in history_source["scene_objects"] if a["id"] == asset["id"]] != [asset]
            or [s for s in history_source["spaces"] if s["id"] == space["id"]] != [space]):
        _fail("Historical physical asset or space differs from inherited canonical identity")
    history_schedule = json.loads((historical.parent / "episode_plan.json").read_text(encoding="utf8"))
    ep = history_schedule["episodes"][history_index - 1]
    if plan_digest(history["prior_plan"]) != ep["plan_sha256"]:
        _fail("Historical alias episode plan mismatch")
    ref = binding["history_beat_ref"]
    if type(ref) is not int or not 1 <= ref <= len(ep["beats"]):
        _fail("Invalid historical alias beat reference")
    historical_beat = ep["beats"][ref - 1]
    script = json.loads((historical / "script_result.json").read_text(encoding="utf8"))
    if len(history_source["shots"]) != len(script["shots"]):
        _fail("Historical alias source/projected shot mismatch")

    def uses_vehicle(shot):
        frames = shot.get("frame_assets") or {}
        buckets = [frames.get("ff") or [], frames.get("lf") or [], *(frames.get("kfs") or [])]
        return any(space["id"] in b for b in buckets if isinstance(b, list))

    if not any(ref in raw.get("beat_refs", []) and uses_vehicle(projected)
               for raw, projected in zip(history_source["shots"], script["shots"], strict=True)):
        _fail("Historical alias beat does not actually mount the inherited vehicle")
    return {"asset_id": asset["id"], "canonical_name": asset["name"], "asset_sha256": plan_digest(asset),
            "space_id": space["id"], "prior_revision": prior_revision,
            "historical_revision": history["prior_handoff_revision"],
            "historical_beat": historical_beat, "current_evidence": current_evidence}


def bind_capacity_asset_alias_review(response, directory, schedule, proof, *, call_id):
    """A separate actual semantic identity review, without changing original capacity proof."""
    if (not isinstance(response, dict) or response.keys() != {"bindings"}
            or not isinstance(response["bindings"], list) or not isinstance(call_id, str) or not call_id):
        _fail("Invalid independent cross-chapter asset review")
    bindings = []
    names, ids, evidence_keys = {}, {}, set()
    for row in response["bindings"]:
        context = _capacity_alias_verified_context(directory, schedule, proof, row)
        name, asset_id = row["asset_name"], row["asset_id"]
        key = (name, asset_id, row["source_ref"], row["history_relative_dir"], row["history_beat_ref"])
        if (key in evidence_keys or names.get(name, asset_id) != asset_id or ids.get(asset_id, name) != name):
            _fail("Duplicate evidence or conflicting independent asset identity binding")
        names[name] = asset_id
        ids[asset_id] = name
        evidence_keys.add(key)
        bindings.append({"input": row, "verified": context})
    body = {"schema": "step01.chapter_capacity_asset_alias.v1", "capacity_proof_sha256": proof["proof_sha256"],
            "plan_sha256": schedule["v2"]["plan_sha256"], "source_sha256": proof["source_sha256"],
            "review_call_id": call_id, "bindings": bindings}
    return {**body, "proof_sha256": plan_digest(body)}


def review_capacity_asset_aliases(directory, schedule, proof, candidates, budget):
    """Review only preverified historical/current identity candidates; no free-form alias invention."""
    from _text_gen import TextGenerationRequest, create_service
    from shared.call_ledger import call_phase

    packet = [{"candidate": row, "verified": _capacity_alias_verified_context(directory, schedule, proof, row)}
              for row in candidates]
    if not packet:
        _fail("No exact cross-chapter asset identity evidence to review")
    string = {"type": "string"}
    props = {"asset_name": string, "asset_id": string, "source_ref": string,
             "history_relative_dir": string, "history_beat_ref": {"type": "integer"}}
    row_schema = {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}
    schema = {"name": "director_chapter_capacity_asset_alias_review", "strict": True, "schema": {
        "type": "object", "properties": {"bindings": {"type": "array", "items": row_schema}},
        "required": ["bindings"], "additionalProperties": False}}
    budget.record_logical("capacity_review")
    budget.consume("capacity_review")
    with call_phase("step01_v2_capacity_review"):
        r = create_service().generate(TextGenerationRequest(
            system_prompt="你是独立跨章原文与真实资产身份复核者，只输出JSON。",
            user_prompt=("独立确认当前精确原文的载具是否确指历史已提交、实际出镜并继承至前章的同一物理实例。"
                         "不能仅因同类/简称/唯一候选认定相同；需对比实际人物、事件、时间回忆、地点或活动等语义证据。"
                         "只允许逐字返回候选中真正同一物体的candidate字段；无法确认或存在歧义返回空bindings。"
                         "同一身份的不同历史证据可以同时确认，但同一原文载具不允许指向不同身份。不更改任何资产名、ID、尺寸、空间、容量或历史证据。候选已通过机械来源验证，不代表语义批准。\n"
                         + json.dumps(packet, ensure_ascii=False)),
            json_schema=schema, max_tokens=3000, timeout_sec=180, temperature=0.1, reasoning_effort="medium",
        ))
    if not r.success or r.truncated or not r.call_id:
        _fail("Incomplete real cross-chapter asset review")
    try:
        payload = json.loads(r.text)
    except (ValueError, TypeError):
        _fail("Malformed real cross-chapter asset review JSON")
    if (not isinstance(payload, dict) or not isinstance(payload.get("bindings"), list)
            or any(row not in candidates for row in payload["bindings"])):
        _fail("Cross-chapter asset review returned an unoffered identity")
    return bind_capacity_asset_alias_review(payload, directory, schedule, proof, call_id=r.call_id)


def capacity_requirements_with_aliases(directory, schedule, proof):
    path = capacity_asset_alias_path(directory, schedule)
    if not path.is_file():
        return proof["vehicles"]
    saved = json.loads(path.read_text(encoding="utf8"))
    if not isinstance(saved, dict) or not isinstance(saved.get("bindings"), list):
        _fail("Malformed cross-chapter asset alias proof")
    rebuilt = bind_capacity_asset_alias_review(
        {"bindings": [r["input"] for r in saved["bindings"]]}, directory, schedule, proof,
        call_id=saved["review_call_id"],
    )
    if saved != rebuilt:
        _fail("Cross-chapter asset alias proof changed or is not bound to current exact evidence")
    mapping = {}
    for row in rebuilt["bindings"]:
        mapping.setdefault(row["input"]["asset_name"], row["verified"])
    return [{**r, "inherited_asset_binding": mapping[r["asset_name"]]} if r["asset_name"] in mapping else r
            for r in proof["vehicles"]]


REVEAL_SCHEMA = "director_scoped_region_identity_reveal"
REVEAL_PHASE = "step01_v2_region_identity_reveal"
REVEAL_SYSTEM = "独立核验原文同一物理人物。只输出JSON；证据不足时两个字段均为空。"


def _reveal_packet(plan, proof, arrival, episode_index):
    if not proof or arrival["episode_index"] != episode_index:
        return None
    from .actor_identity import base_identity_proof, verify_identity_proof
    proof = verify_identity_proof(base_identity_proof(proof), plan)
    label = arrival["actor_label"]
    if any(label in [g["canonical"], *g["aliases"]] for g in proof["groups"]):
        return None
    fact = arrival["source_ref"].rsplit(".e", 1)[0]
    groups = [g for g in proof["groups"] if any(e["fact_id"] == fact for e in g["evidence"])]
    beats = plan.get("shot_beats") or []
    index = arrival["beat_ref"] - 1
    if not groups or not 0 <= index < len(beats):
        return None
    bare = {k: v for k, v in arrival.items() if k != "scoped_identity_binding"}
    return {"version": 1, "plan_sha256": plan_digest(plan), "identity_proof_sha256": proof["proof_sha256"],
            "episode_index": episode_index, "arrival": bare,
            "neighbor_beats": [{"beat_ref": i + 1, "beat": beats[i]}
                               for i in range(max(0, index - 1), min(len(beats), index + 2))],
            "candidate_groups": groups}


def _reveal_prompt(packet):
    return ("判断该原文位置的匿名到达者是否被相邻精确原文明确揭示为已批准身份组的一员。"
            "若可确认，返回该组canonical及本次原文中指向该人的具体称谓registry_alias（必须逐字位于arrival.beat_evidence，"
            "比actor_label更具体，且不是既有组名）。二者仅在这一episode和beat的到达及其连续物理人物有效；"
            "不能用含糊代词、猜测、导演文案或候选唯一性批准。证据不足则均为空。\n"
            + json.dumps(packet, ensure_ascii=False, sort_keys=True, separators=(",", ":")))


def _reveal_archive_rows(packet, ledger):
    if ledger is None:
        return []
    try:
        ledger = Path(ledger).absolute()
        if ledger.resolve(strict=True) != ledger:
            return []
        digest = hashlib.sha256(("system:" + REVEAL_SYSTEM + "\nuser:" + _reveal_prompt(packet)).encode("utf8")).hexdigest()
        return [r for line in ledger.read_text(encoding="utf-8-sig").splitlines() if line.strip()
                for r in [json.loads(line)] if r.get("schema") == REVEAL_SCHEMA and r.get("phase") == REVEAL_PHASE
                and r.get("prompt_sha256") == digest]
    except (OSError, ValueError, TypeError, AttributeError):
        return []


def _reveal_decision(packet, ledger):
    rows = _reveal_archive_rows(packet, ledger)
    if len(rows) != 1:
        return None
    r = rows[0]
    try:
        cid = r["call_id"]
        if (not isinstance(cid, str) or not cid.isascii() or not cid.isalnum() or r.get("ok") is not True
                or r.get("archived") is not True or r.get("truncated") is not False or r.get("finish_reason") != "stop" or r.get("error")):
            return None
        directory = Path(ledger).absolute().parent / "step01_call_bodies"
        path = directory / (cid + ".txt")
        if directory.resolve(strict=True) != directory or path.resolve(strict=True) != path or Path(r["response_path"]).resolve(strict=True) != path:
            return None
        data = path.read_bytes()
        if len(data) != r.get("response_bytes") or hashlib.sha1(data).hexdigest() != r.get("response_sha1"):
            return None
        answer = json.loads(data)
        if not isinstance(answer, dict) or answer.keys() != {"canonical", "registry_alias"}:
            return None
        canonical, alias = answer["canonical"], answer["registry_alias"]
        label = packet["arrival"]["actor_label"]
        known = {n for g in packet["candidate_groups"] for n in [g["canonical"], *g["aliases"]]}
        if (canonical not in {g["canonical"] for g in packet["candidate_groups"]} or not isinstance(alias, str)
                or not label in alias or len(label) >= len(alias) or alias != alias.strip() or alias in known
                or alias not in packet["arrival"]["beat_evidence"]):
            return None
        return {"canonical": canonical, "registry_alias": alias, "review_call_id": cid,
                "packet_sha256": plan_digest(packet)}
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None


def capacity_with_scoped_reveals(requirements, plan, proof, episode_index, ledger, *, budget=None):
    """An additive, episode-bound archive receipt, not a chapter/global alias."""
    from copy import deepcopy
    result = deepcopy(requirements or [])
    for vehicle in result:
        for role in vehicle.get("required_regions", []):
            for arrival in role.get("arrivals", []):
                arrival.pop("scoped_identity_binding", None)
                packet = _reveal_packet(plan, proof, arrival, episode_index)
                if not packet:
                    continue
                if budget is not None and not _reveal_archive_rows(packet, ledger) and budget.has_remaining(3):
                    from _text_gen import TextGenerationRequest, create_service
                    from shared.call_ledger import call_phase, ledger_path
                    if ledger is not None and ledger_path() is not None and Path(ledger).absolute() == Path(ledger_path()).absolute():
                        props = {"canonical": {"type": "string", "enum": ["", *[g["canonical"] for g in packet["candidate_groups"]]]},
                                 "registry_alias": {"type": "string"}}
                        schema = {"name": REVEAL_SCHEMA, "strict": True, "schema": {"type": "object", "properties": props,
                                  "required": list(props), "additionalProperties": False}}
                        budget.record_logical("capacity_review")
                        budget.consume("capacity_review")
                        with call_phase(REVEAL_PHASE):
                            create_service().generate(TextGenerationRequest(system_prompt=REVEAL_SYSTEM,
                                user_prompt=_reveal_prompt(packet), json_schema=schema, max_tokens=1500,
                                timeout_sec=180, temperature=0.1, reasoning_effort="medium"))
                decision = _reveal_decision(packet, ledger)
                if decision:
                    arrival["scoped_identity_binding"] = decision
    return result


def capacity_issues(skeleton, requirements, episode_index):
    issues = []
    spaces = skeleton.get("spaces") or []
    assets = skeleton.get("scene_objects") or []
    for row in requirements or []:
        if episode_index not in row["episode_indices"]:
            continue
        asset = resolve_capacity_asset(assets, spaces, row)
        if asset is None:
            issues.append({"code": "CHAPTER_VEHICLE_UNBOUND", "path": "scene_objects",
                           "message": f"Use one vehicle with exact reviewed narrative label {row['asset_name']!r}"})
            continue
        try:
            major, minor = sorted((float(asset["length_m"]), float(asset["width_m"])), reverse=True)
        except (TypeError, ValueError, KeyError):
            continue  # The original compiler shape/dimension checks own malformed assets.
        matched_spaces = [s for s in spaces if s.get("scene_object") == asset.get("id") and s.get("kind") == "vehicle"]
        required_roles = {reg["role"] for reg in row.get("required_regions", [])}
        for region_spec in row.get("required_regions", []):
            for arrival in region_spec["arrivals"]:
                binding = arrival.get("scoped_identity_binding")
                if arrival["episode_index"] != episode_index or not binding:
                    continue
                if any(a.get("name") == binding["registry_alias"] for a in skeleton.get("actors", [])):
                    issues.append({"code": "CHAPTER_REGION_ACTOR_DUPLICATE", "path": "actors",
                                   "message": f"Independently reviewed {arrival['beat_uid']} identifies {binding['registry_alias']!r} as {binding['canonical']!r}. Use the existing single physical actor from the start; do not register the narrative alias."})
        if required_roles:
            resolved = [resolve_vehicle_region(row, reg, asset, matched_spaces[0])
                        for reg in row.get("required_regions", [])] if len(matched_spaces) == 1 else []
            ids = [region.get("id") for region in resolved if region is not None]
            if len(ids) != len(required_roles) or len(set(ids)) != len(ids) or any(not rid for rid in ids):
                issues.append({"code": "CHAPTER_VEHICLE_REGION_UNBOUND", "path": "spaces",
                               "message": f"Vehicle {row['asset_name']!r} requires uniquely bound region.role labels {sorted(required_roles)} from first registration, preserve inherited IDs and roles."})
        if major < row["min_major_m"] or minor < row["min_minor_m"]:
            issues.append({"code": "CHAPTER_VEHICLE_CAPACITY_CONFLICT", "path": "scene_objects",
                           "message": f"Chapter evidence requires {row['asset_name']!r} to support {len(row['peak_actor_labels'])} simultaneous actors and {len(required_roles)} functional regions: "
                                      f"at least {row['min_major_m']}m x {row['min_minor_m']}m; "
                                      "lock compatible dimensions at FIRST registration, never resize an inherited asset."})
    return issues


ARRIVAL_REVIEW_SCHEMA = "director_scoped_region_arrival_review"
ARRIVAL_REVIEW_PHASE = "step01_v2_region_arrival_review"
ARRIVAL_REVIEW_SYSTEM = "独立原文物理主体复核。只返回JSON；不得补写故事、别名或动作。"


def _arrival_review_prompt(packet):
    return ("只判断精确原文中本次匿名主体是否确指候选中实际到达指定区域的同一个物理人物。"
            "结合冻结镜头的事件、目的和原文，不得仅凭唯一可选者推定身份。若不同、歧义或证据不足，返回空 actor_id。"
            "只选择给定候选 actor_id；仅对此源位置、此镜、此目的地有效，不是全局别名。\n"
            + json.dumps(packet, ensure_ascii=False, sort_keys=True, separators=(",", ":")))


def _arrival_archive_rows(packet, ledger):
    if ledger is None:
        return []
    try:
        ledger = Path(ledger).absolute()
        if ledger.resolve(strict=True) != ledger:
            return []
        digest = hashlib.sha256(("system:" + ARRIVAL_REVIEW_SYSTEM + "\nuser:" + _arrival_review_prompt(packet)).encode("utf8")).hexdigest()
        return [r for line in ledger.read_text(encoding="utf-8-sig").splitlines() if line.strip()
                for r in [json.loads(line)] if r.get("schema") == ARRIVAL_REVIEW_SCHEMA
                and r.get("phase") == ARRIVAL_REVIEW_PHASE and r.get("prompt_sha256") == digest]
    except (OSError, ValueError, TypeError, AttributeError):
        return []


def _reviewed_arrival_actor(packet, ledger):
    rows = _arrival_archive_rows(packet, ledger)
    if len(rows) != 1:
        return None
    row = rows[0]
    try:
        call_id = row["call_id"]
        if (not isinstance(call_id, str) or not call_id.isascii() or not call_id.isalnum()
                or row.get("ok") is not True or row.get("archived") is not True
                or row.get("truncated") is not False or row.get("finish_reason") != "stop" or row.get("error")):
            return None
        directory = Path(ledger).absolute().parent / "step01_call_bodies"
        body = directory / (call_id + ".txt")
        if directory.resolve(strict=True) != directory or body.resolve(strict=True) != body or Path(row["response_path"]).resolve(strict=True) != body:
            return None
        data = body.read_bytes()
        if len(data) != row.get("response_bytes") or hashlib.sha1(data).hexdigest() != row.get("response_sha1"):
            return None
        answer = json.loads(data)
        if not isinstance(answer, dict) or answer.keys() != {"actor_id"}:
            return None
        actor_id = answer["actor_id"]
        return actor_id if actor_id in {r["actor_id"] for r in packet["candidates"]} else None
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None


def review_scoped_arrivals(packets, budget, ledger):
    """Only request review for mechanically verified exact local transitions."""
    from _text_gen import TextGenerationRequest, create_service
    from shared.call_ledger import call_phase, ledger_path

    if ledger is None or ledger_path() is None or Path(ledger).absolute() != Path(ledger_path()).absolute():
        return
    for packet in packets:
        if _arrival_archive_rows(packet, ledger) or not budget.has_remaining(2):
            continue
        schema = {"name": ARRIVAL_REVIEW_SCHEMA, "strict": True, "schema": {"type": "object",
            "properties": {"actor_id": {"type": "string", "enum": ["", *sorted({r["actor_id"] for r in packet["candidates"]})]}},
            "required": ["actor_id"], "additionalProperties": False}}
        budget.record_logical("capacity_review")
        budget.consume("capacity_review")
        with call_phase(ARRIVAL_REVIEW_PHASE):
            create_service().generate(TextGenerationRequest(system_prompt=ARRIVAL_REVIEW_SYSTEM,
                user_prompt=_arrival_review_prompt(packet), json_schema=schema, max_tokens=1500,
                timeout_sec=180, temperature=0.1, reasoning_effort="medium"))


def region_arrival_issues(source, projected, plan, requirements, episode_index, *, visual_actor_obligations=(),
                          review_ledger=None, review_packets=None):
    """A frozen region arrival needs an exact on-screen actor transition, not prose alone."""
    from .actor_identity import actor_identity_lookup
    speaker_ids, _ = actor_identity_lookup(source.get("actors", []), plan, source.get("actor_identity_contract"))
    actor_names = {row["id"]: row["name"] for row in source.get("actors", [])}
    issues = []
    requirements = capacity_with_scoped_reveals(requirements, plan, source.get("actor_identity_contract"), episode_index, review_ledger)
    for vehicle in requirements or []:
        if episode_index not in vehicle["episode_indices"]:
            continue
        asset = resolve_capacity_asset(source.get("scene_objects", []), source.get("spaces", []), vehicle)
        if asset is None:
            continue  # capacity_issues owns registry conflict.
        spaces = [x for x in source.get("spaces", []) if x.get("scene_object") == asset["id"]]
        if len(spaces) != 1:
            continue
        space = spaces[0]
        for role in vehicle.get("required_regions", []):
            region = resolve_vehicle_region(vehicle, role, asset, space)
            if region is None:
                continue  # capacity_issues owns missing/ambiguous region bindings.
            destination = {"space_id": space["id"], "region_id": region["id"]}
            for arrival in role["arrivals"]:
                if arrival["episode_index"] != episode_index:
                    continue
                actor_id = speaker_ids.get(arrival["actor_label"])
                binding = arrival.get("scoped_identity_binding")
                if actor_id is None and binding:
                    actor_id = speaker_ids.get(binding["canonical"])
                if actor_id is None:
                    # Anonymous reference is context-dependent, never a global alias.
                    # The independently verified omitted-subject audit can bind the one
                    # actual anonymous physical actor to this exact frozen beat.
                    scoped = {speaker_ids[o["name"]] for o in visual_actor_obligations
                              if o.get("name") in speaker_ids and o.get("audit_call_id") and o.get("audited_revision")
                              and arrival["beat_ref"] in o.get("beat_refs", [])
                              and any(b.get("beat_ref") == arrival["beat_ref"]
                                      and arrival["beat_evidence"] in str(b.get("beat") or "")
                                      for b in o.get("frozen_beats", []))}
                    if len(scoped) == 1:
                        actor_id = next(iter(scoped))
                target_shots = []
                witnesses = []
                for idx, (raw, shot) in enumerate(zip(source["shots"], projected["shots"], strict=True), 1):
                    if arrival["beat_ref"] not in raw["beat_refs"]:
                        continue
                    target_shots.append(idx)
                    frames = raw["frames"]
                    frame_rows = [("ff", frames["first"]), *((f"kf{j}", fr) for j, fr in enumerate(frames.get("samples", []))), ("lf", frames["last"])]
                    for fid, frame in frame_rows:
                        for event in frame.get("events", []):
                            subject = event.get("actor_id")
                            if (subject not in actor_names or event.get("op") not in ("enter", "move")
                                    or event.get("to") != destination):
                                continue
                            rows = shot.get("frame_layouts", {})
                            layout = rows.get("kfs", [])[int(fid[2:])] if fid.startswith("kf") else rows.get(fid, [])
                            if not any(r.get("name") == actor_names[subject] and r.get("on_screen") is True
                                       and r.get("support") == {"id": destination["space_id"], "region_id": destination["region_id"]}
                                       for r in layout):
                                continue
                            changes = (shot.get("director_state_delta") or {}).get("changes", [])
                            if any(c.get("kind") == "actor_location" and c.get("frame") == fid and c.get("id") == subject
                                   and c.get("after") == destination for c in changes):
                                witnesses.append({"actor_id": subject, "actor_name": actor_names[subject],
                                                  "shot_id": idx, "frame_id": fid, "event": event})
                if actor_id is None and witnesses and (review_ledger is not None or review_packets is not None):
                    beats = plan.get("shot_beats") or []
                    number = arrival["beat_ref"]
                    if 1 <= number <= len(beats):
                        packet = {"version": 1, "plan_sha256": plan_digest(plan), "episode_index": episode_index,
                                  "arrival": arrival, "destination": destination, "region_role": role["role"],
                                  "beat": beats[number - 1], "candidates": witnesses}
                        actor_id = _reviewed_arrival_actor(packet, review_ledger)
                        if actor_id is None and review_packets is not None:
                            review_packets.append(packet)
                passed = actor_id is not None and any(w["actor_id"] == actor_id for w in witnesses)
                if not passed:
                    issues.append({"code": "CHAPTER_REGION_ARRIVAL_MISSING", "severity": "hard",
                                   "shot_id": target_shots[0] if target_shots else None,
                                   "entity_id": arrival["actor_label"], "field_path": "frames.events",
                                   "detail": f"Frozen beat {arrival['beat_uid']} requires a visible arrival into exact vehicle region role {role['role']!r}; actual transition must reach {destination} and be visible at that frame.",
                                   "source_ref": arrival["source_ref"], "beat_refs": [arrival["beat_ref"]],
                                   "actor_id": actor_id, "destination": destination, "region_role": role["role"],
                                   "repairable": False})
    return issues
