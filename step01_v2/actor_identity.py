"""Explicit, evidence-bound actor aliases for a frozen Route A chapter.

No fuzzy matching. A registered alias group denotes one physical actor, while
the original registry label and frozen speaker text remain unchanged.
"""
from __future__ import annotations

import hashlib
from copy import deepcopy

from shared.plan_cache import plan_digest
from .compiler import SpatialIrError

SCHEMA = "step01.actor_identity_proof.v1"
LINEAGE_SCHEMA = "step01.actor_identity_proof.v2"


def _fail(message):
    raise SpatialIrError("ACTOR_IDENTITY_PROOF_INVALID", "actor_identity_contract", message)


def _label(value):
    return isinstance(value, str) and bool(value) and value == value.strip() and len(value) <= 128


def verify_identity_proof(proof, plan, novel_text=None):
    if proof is None:
        return None
    fields = {"schema", "source_sha256", "voice_lock_sha256", "review_call_id", "groups", "proof_sha256"}
    if (not isinstance(proof, dict) or proof.get("schema") not in {SCHEMA, LINEAGE_SCHEMA}
            or proof.keys() != (fields | {"lineage"} if proof.get("schema") == LINEAGE_SCHEMA else fields)
            or not _label(proof["review_call_id"])):
        _fail("Identity proof must have the exact versioned shape and independent review ID")
    body = {k: v for k, v in proof.items() if k != "proof_sha256"}
    if proof["proof_sha256"] != plan_digest(body):
        _fail("Identity proof digest changed")
    voice = (plan or {}).get("voice_contract") or {}
    lock = voice.get("lock") or {}
    identity = (plan or {}).get("lightweight_plan") or {}
    if (identity.get("route") != "two_stage_v2"
            or proof["voice_lock_sha256"] != identity.get("voice_lock_sha256")
            or proof["voice_lock_sha256"] != plan_digest(voice)
            or proof["source_sha256"] != lock.get("source_revision")):
        _fail("Identity proof belongs to another frozen chapter")
    if novel_text is not None and hashlib.sha256(novel_text.encode("utf-8")).hexdigest() != proof["source_sha256"]:
        _fail("Identity proof novel changed")
    roster = set((voice.get("stage1") or {}).get("characters") or [])
    fact_spans = {row["uid"]: row.get("sources") or [] for row in lock.get("facts", [])}
    groups = proof["groups"]
    if not isinstance(groups, list):
        _fail("Identity proof groups must be a list")
    seen = set()
    for group in groups:
        if (not isinstance(group, dict) or group.keys() != {"canonical", "aliases", "evidence"}
                or not _label(group["canonical"]) or group["canonical"] not in roster
                or not isinstance(group["aliases"], list) or not group["aliases"]
                or not all(_label(v) for v in group["aliases"])):
            _fail("Canonical identity or aliases malformed")
        names = [group["canonical"], *group["aliases"]]
        if len(set(names)) != len(names) or seen.intersection(names):
            _fail("An actor name belongs to several confirmed identity groups")
        seen.update(names)
        if not isinstance(group["evidence"], list) or not group["evidence"]:
            _fail("Alias group lacks explicit source evidence")
        for row in group["evidence"]:
            if (not isinstance(row, dict) or row.keys() != {"fact_id", "start", "end", "excerpt"}
                    or not isinstance(row["fact_id"], str) or row["fact_id"] not in fact_spans or type(row["start"]) is not int
                    or type(row["end"]) is not int or not isinstance(row["excerpt"], str)
                    or not _label(row["excerpt"].strip())
                    or not 0 <= row["start"] < row["end"]
                    or len(row["excerpt"]) != row["end"] - row["start"]
                    or not any(s["start"] <= row["start"] and row["end"] <= s["end"]
                               for s in fact_spans[row["fact_id"]])):
                _fail("Identity evidence is not within a frozen fact source")
            if novel_text is not None and novel_text[row["start"]:row["end"]] != row["excerpt"]:
                _fail("Identity excerpt no longer matches exact source coordinates")
    if proof["schema"] == LINEAGE_SCHEMA:
        _validate_lineage_shape(proof["lineage"])
        identity_groups(proof)
    return deepcopy(proof)


def _digest(value):
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


_BINDING_KEYS = {"book_name", "book_index", "chapter_index", "script_revision", "ir_sha256", "plan_sha256"}


def _validate_lineage_shape(lineage):
    if (not isinstance(lineage, dict) or lineage.keys() != {"prior_binding", "prior_proof_sha256", "bindings"}
            or not _digest(lineage["prior_proof_sha256"]) or not isinstance(lineage["bindings"], list)
            or not lineage["bindings"]):
        _fail("Identity lineage has an invalid shape")
    prior = lineage["prior_binding"]
    if (not isinstance(prior, dict) or prior.keys() != _BINDING_KEYS or not _label(prior["book_name"])
            or any(type(prior[k]) is not int or prior[k] < 1 for k in ("book_index", "chapter_index"))
            or not all(_digest(prior[k]) for k in ("script_revision", "ir_sha256", "plan_sha256"))):
        _fail("Identity lineage predecessor binding is invalid")
    ids = set()
    labels = set()
    for row in lineage["bindings"]:
        if (not isinstance(row, dict) or row.keys() != {"actor_id", "registry_name", "canonical"}
                or not all(_label(value) for value in row.values()) or row["canonical"] == row["registry_name"]
                or row["actor_id"] in ids or labels.intersection({row["registry_name"], row["canonical"]})):
            _fail("Identity lineage contains competing physical identities")
        ids.add(row["actor_id"])
        labels.update({row["registry_name"], row["canonical"]})


def identity_groups(proof):
    """Effective exact groups: current independent review plus carried registry identities.

    Only the authenticated prior registry name and its canonical identity travel.
    Other old nicknames may be used by different people in a later chapter and
    require a new independent review. Never fuzzy-match or rewrite a raw ID.
    """
    groups = deepcopy(proof["groups"])
    owners = {}
    for row in (proof.get("lineage") or {}).get("bindings", []):
        names = {row["registry_name"], row["canonical"]}
        matching = [g for g in groups if names.intersection({g["canonical"], *g["aliases"]})]
        if len(matching) > 1:
            _fail("Current review splits a previously proven physical identity")
        if matching:
            group = matching[0]
            group["aliases"] = sorted((set(group["aliases"]) | names) - {group["canonical"]})
        else:
            group = {"canonical": row["canonical"], "aliases": [row["registry_name"]], "evidence": []}
            groups.append(group)
        canonical = group["canonical"]
        if canonical in owners and owners[canonical] != row["actor_id"]:
            _fail("Current review joins two distinct inherited identity bindings")
        owners[canonical] = row["actor_id"]
    return groups


def _prior_lineage(prior_ctx):
    """Derive only from a native, already-verified predecessor context.

    The caller loads it through load_prior_handoff_context; digests and exact
    registry match are checked again here. Not a free-form sidecar or model hint.
    """
    if not prior_ctx or prior_ctx.get("mode") != "v2":
        return None
    source, plan, handoff = (prior_ctx[key] for key in ("prior_source", "prior_plan", "handoff"))
    binding = handoff["source_binding"]
    if (binding.get("ir_sha256") != plan_digest(source) or binding.get("plan_sha256") != plan_digest(plan)
            or source.get("plan_sha256") != binding.get("plan_sha256")):
        _fail("Identity lineage does not match the verified prior source and frozen plan")
    prior_proof = verify_identity_proof(source.get("actor_identity_contract"), plan)
    if prior_proof is None:
        return None
    raw = {row["id"]: row["name"] for row in source["actors"]}
    inherited = {aid: row["name"] for aid, row in handoff["actors"].items()}
    if raw != inherited:
        _fail("Identity lineage prior registry changed")
    _, canonicals = actor_identity_lookup(source["actors"], plan, prior_proof)
    rows = [{"actor_id": aid, "registry_name": name, "canonical": canonicals[name]}
            for aid, name in sorted(inherited.items()) if name in canonicals and canonicals[name] != name]
    if not rows:
        return None
    lineage = {"prior_binding": {k: binding.get(k) for k in _BINDING_KEYS},
               "prior_proof_sha256": prior_proof["proof_sha256"], "bindings": rows}
    _validate_lineage_shape(lineage)
    return lineage


def prior_identity_review_candidates(prior_ctx):
    """Expose source-proven prior aliases as review candidates, not new authorization."""
    if not prior_ctx or prior_ctx.get("mode") != "v2":
        return []
    _prior_lineage(prior_ctx)  # verify source / plan / registry even if no carried row
    prior = verify_identity_proof(prior_ctx["prior_source"].get("actor_identity_contract"), prior_ctx["prior_plan"])
    return ([{"prior_proof_sha256": prior["proof_sha256"], **g} for g in prior["groups"]]
            if prior else [])


def bind_identity_lineage(proof, plan, prior_ctx):
    """Bind immutable prior physical alias claims to the new chapter proof."""
    value = verify_identity_proof(proof, plan)
    if value is None:
        _fail("Current identity evidence required before binding historical identities")
    lineage = _prior_lineage(prior_ctx)
    if value["schema"] == LINEAGE_SCHEMA:
        return verify_identity_lineage(value, plan, prior_ctx)
    if lineage is None:
        return value
    body = {k: v for k, v in value.items() if k != "proof_sha256"}
    body.update(schema=LINEAGE_SCHEMA, lineage=lineage)
    return verify_identity_proof({**body, "proof_sha256": plan_digest(body)}, plan)


def verify_identity_lineage(proof, plan, prior_ctx):
    """Compare the certificate to actual predecessor context, not its self-hash."""
    value = verify_identity_proof(proof, plan)
    expected = _prior_lineage(prior_ctx)
    if (value or {}).get("lineage") != expected:
        _fail("Identity lineage does not match the actual predecessor; use a verified isolated migration")
    return value


def actor_identity_lookup(actors, plan, proof):
    """Map all approved names to exactly one registered physical actor."""
    names = {}
    if not isinstance(actors, list):
        _fail("Actor registry must be a list")
    for row in actors:
        if not isinstance(row, dict) or not _label(row.get("name")) or not _label(row.get("id")):
            _fail("Actor registry has an invalid ID or name")
        name, aid = row["name"], row["id"]
        if name in names:
            _fail("Duplicate actor registration")
        names[name] = aid
    if not proof:
        return names, {}
    verify_identity_proof(proof, plan)
    canonical_by_name = {}
    for group in identity_groups(proof):
        group_names = [group["canonical"], *group["aliases"]]
        present = [name for name in group_names if name in names]
        if len(present) > 1:
            raise SpatialIrError("DUPLICATE_ACTOR_IDENTITY", "actors",
                                 f"Approved identity {group['canonical']!r} is registered twice ({present}); "
                                 "retain the inherited actor ID/name and all of its initial state. "
                                 "Use that one physical actor for every approved speaker alias; do not create or merge extra locations.")
        if present:
            aid = names[present[0]]
            for name in group_names:
                names[name] = aid
                canonical_by_name[name] = group["canonical"]
    # A carried registry identity cannot silently be rebound to a new raw ID.
    for row in (proof.get("lineage") or {}).get("bindings", []):
        aid = row["actor_id"]
        registry_name = row["registry_name"]
        if ((registry_name in names and names[registry_name] != aid)
                or (aid in {actor["id"] for actor in actors} and not any(
                    actor["id"] == aid and actor["name"] == registry_name for actor in actors))):
            _fail("Inherited canonical identity was rebound to a different physical actor ID or registry name")
    return names, canonical_by_name


def proof_path(chapter_dir, plan):
    """One certificate per frozen voice lock; no overwriting another plan."""
    from pathlib import Path
    digest = (plan.get("lightweight_plan") or {}).get("voice_lock_sha256")
    if not isinstance(digest, str) or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
        _fail("Invalid frozen voice lock digest")
    root = Path(chapter_dir)
    return root / f"director_actor_identity_{digest}.json"


def bind_identity_review(response, *, call_id, plan, novel_text):
    """Bind the independent semantic review to exact unambiguous source coordinates."""
    if not isinstance(response, dict) or response.keys() != {"groups"} or not isinstance(response["groups"], list):
        _fail("Independent identity review must return groups array")
    voice = plan["voice_contract"]
    fact_spans = [(f["uid"], s["start"], s["end"]) for f in voice["lock"]["facts"] for s in f["sources"]]
    groups = []
    for group in response["groups"]:
        if (not isinstance(group, dict) or group.keys() != {"canonical", "aliases", "source_excerpts"}
                or not isinstance(group["source_excerpts"], list) or len(set(
                    x for x in group["source_excerpts"] if isinstance(x, str))) < 2):
            _fail("Every independently confirmed group needs two distinct exact source excerpts")
        evidence = []
        for excerpt in group["source_excerpts"]:
            if not _label(excerpt) or len(excerpt) < 4:
                _fail("Identity excerpt must be a sufficiently specific exact original phrase")
            positions = set()
            start = novel_text.find(excerpt)
            while start != -1:
                end = start + len(excerpt)
                if any(a <= start and end <= b for _, a, b in fact_spans):
                    positions.add((start, end))
                start = novel_text.find(excerpt, start + 1)
            if len(positions) != 1:
                _fail("Identity excerpt must resolve once inside the locked novel facts")
            start, end = next(iter(positions))
            fid = next(fid for fid, a, b in fact_spans if a <= start and end <= b)
            evidence.append({"fact_id": fid, "start": start, "end": end, "excerpt": excerpt})
        groups.append({"canonical": group["canonical"], "aliases": group["aliases"], "evidence": evidence})
    body = {"schema": SCHEMA, "source_sha256": voice["lock"]["source_revision"],
            "voice_lock_sha256": plan_digest(voice), "review_call_id": call_id, "groups": groups}
    return verify_identity_proof({**body, "proof_sha256": plan_digest(body)}, plan, novel_text)


def load_identity_proof(chapter_dir, plan, novel_text):
    """Read the exact scoped proof; retain compatibility with a previously reviewed sidecar."""
    import json
    from pathlib import Path
    path = proof_path(chapter_dir, plan)
    if not path.is_file():
        path = Path(chapter_dir) / "director_actor_identity.json"
    if not path.is_file():
        return None
    return verify_identity_proof(json.loads(path.read_text(encoding="utf-8")), plan, novel_text)


def identity_evidence_catalog(plan, novel_text):
    """Enumerate explicit source-coordinate choices, never ask a model to transcribe."""
    result = {}
    for fact in plan["voice_contract"]["lock"]["facts"]:
        seen = set()
        def add(start, end):
            while start < end and novel_text[start].isspace():
                start += 1
            while end > start and novel_text[end - 1].isspace():
                end -= 1
            if 4 <= end - start <= 128 and (start, end) not in seen:
                seen.add((start, end))
                ref = f"{fact['uid']}.e{len(seen)}"
                result[ref] = {"fact_id": fact["uid"], "start": start, "end": end,
                               "excerpt": novel_text[start:end]}
        for source in fact["sources"]:
            start, end = source["start"], source["end"]
            add(start, end)
            if end - start > 128:
                # Overlapping bounded source windows retain boundary context.
                for at in range(start, end, 96):
                    add(at, min(at + 128, end))
            left = start
            for i in range(start, end):
                if novel_text[i] in "。！？；.!?;\n":
                    add(left, i + 1)
                    left = i + 1
            add(left, end)
    return result


def _identity_nonoverlap(left, right):
    return left["end"] <= right["start"] or right["end"] <= left["start"]


def identity_overlap_feedback(response, catalog):
    """Report exact coordinate conflicts and unapproved structural alternatives."""
    conflicts = []
    if not isinstance(response, dict) or not isinstance(response.get("groups"), list):
        return conflicts
    for group in response["groups"]:
        if not isinstance(group, dict) or not isinstance(group.get("source_refs"), list):
            continue
        refs = group["source_refs"]
        if not all(isinstance(ref, str) and ref in catalog for ref in refs):
            continue
        refs = list(dict.fromkeys(refs))
        rows = [catalog[ref] for ref in refs]
        if len(rows) < 2 or any(_identity_nonoverlap(a, b) for a in rows for b in rows):
            continue
        # Alternatives are exact original catalog intervals inside the actual
        # reviewed spans, not new semantic evidence or automatic replacements.
        eligible = [(ref, row) for ref, row in catalog.items()
                    if any(row["fact_id"] == old["fact_id"] and old["start"] <= row["start"]
                           and row["end"] <= old["end"] for old in rows)]
        pairs = [(a, b) for i, a in enumerate(eligible) for b in eligible[i + 1:]
                 if _identity_nonoverlap(a[1], b[1])]
        pairs.sort(key=lambda pair: (
            -sum(row["end"] - row["start"] for _, row in pair),
            sum(ref not in refs for ref, _ in pair),
            tuple(ref for ref, _ in pair),
        ))
        conflicts.append({
            "canonical": group.get("canonical"), "aliases": group.get("aliases"),
            "overlapping_refs": [{"ref": ref, "span": [catalog[ref]["start"], catalog[ref]["end"]]}
                                 for ref in refs],
            "structural_only_unapproved_pairs": [[a[0], b[0]] for a, b in pairs[:4]],
        })
    return conflicts


def bind_identity_review_refs(response, *, call_id, plan, novel_text):
    if not isinstance(response, dict) or response.keys() != {"groups"} or not isinstance(response["groups"], list):
        _fail("Independent identity review must return groups array")
    catalog = identity_evidence_catalog(plan, novel_text)
    overlap = identity_overlap_feedback(response, catalog)
    if overlap:
        _fail("Identity source_refs must substantiate two distinct nonoverlapping source occurrences: "
              + repr(overlap))
    groups = []
    for group in response["groups"]:
        if (not isinstance(group, dict) or group.keys() != {"canonical", "aliases", "source_refs"}
                or not isinstance(group["source_refs"], list)
                or not all(isinstance(ref, str) and ref in catalog for ref in group["source_refs"])
                or len(set(group["source_refs"])) < 2):
            _fail("Each alias group needs at least two distinct valid source_refs from the exact catalog")
        refs = group["source_refs"]
        rows = [catalog[ref] for ref in dict.fromkeys(refs)]
        if not any(_identity_nonoverlap(a, b) for a in rows for b in rows):
            _fail("Identity source_refs must substantiate two distinct nonoverlapping source occurrences")
        groups.append({"canonical": group["canonical"], "aliases": group["aliases"], "evidence": rows})
    voice = plan["voice_contract"]
    body = {"schema": SCHEMA, "source_sha256": voice["lock"]["source_revision"],
            "voice_lock_sha256": plan_digest(voice), "review_call_id": call_id, "groups": groups}
    return verify_identity_proof({**body, "proof_sha256": plan_digest(body)}, plan, novel_text)


def review_actor_identities(plan, novel_text, *, budget, model=None, prior_actors=None, review_candidates=None):
    """One independent semantic review before any director authors the chapter."""
    import json
    from _text_gen import TextGenerationRequest, create_service
    from shared.call_ledger import call_phase

    roster = (plan["voice_contract"]["stage1"].get("characters") or [])
    review_schema = {"name": "director_actor_identity_review", "strict": True, "schema": {
        "type": "object", "properties": {"groups": {"type": "array", "items": {
            "type": "object", "properties": {"canonical": {"type": "string"},
                "aliases": {"type": "array", "items": {"type": "string"}},
                "source_refs": {"type": "array", "items": {"type": "string"}}},
            "required": ["canonical", "aliases", "source_refs"], "additionalProperties": False}}},
        "required": ["groups"], "additionalProperties": False}}
    catalog = identity_evidence_catalog(plan, novel_text)
    packet = {"characters": roster, "inherited_actors": prior_actors or {},
              "review_candidates": review_candidates or [],
              "locked_source_catalog": {ref: {"span": [row["start"], row["end"]],
                                               "excerpt": row["excerpt"]}
                                        for ref, row in catalog.items()}}
    prompt = (
        "独立审查小说原文中的物理人物身份。在导演分集之前，只列有锁定原文证据的真名/别名/明确唯一描述称谓。"
        "每组canonical必须逐字取自冻结characters；aliases仅是同一实际人物的其他唯一称谓。"
        "特别核对characters中是否另有称谓其实是后来揭名的同一人物，以及描写性称谓。"
        "review_candidates仅为待独立核验的候选（不是身份授权），逐组核对原文，证据明确的纳入同一canonical组；不支持的剔除。"
        "核对inherited_actors中的实际登记name，不仅核对原文称谓。原文写法与继承原名不同而原文连续证据明确为同一人物时，aliases必须包含实际登记原名；不可仅凭字形相似合并。"
        "优先直接揭名或连续唯一实体，不合并同称谓多人、代词或猜测相似身份。"
        "每组选择至少两个不同、不重叠的locked_source_catalog证据编号，须分别支持身份归属和别名；"
        "span=[start,end)是原文半开坐标；两证据须一项end≤另一项start。编号不同但坐标包含或交叠不算两处。"
        "修订反馈中的structural_only_unapproved_pairs仅证明坐标不重叠，必须独立核验语义，不得自动采纳。"
        "每个alias都必须有明确证据，禁止臆造惯用称谓、简称。别名组不得重叠，不确定就不合并。"
        "不要抄写原文，只选实际目录编号；不得改写角色/声音/剧情。\n"
        + json.dumps(packet, ensure_ascii=False) + "\n完整原文供上下文核验：\n" + novel_text
        + '\n输出严格JSON，groups每项恰好三个键：canonical、aliases、source_refs。'
          'source_refs为locked_source_catalog中已经存在的证据编号数组，至少两个不同且不重叠的原文位置。'
          '示意格式（编号不代表实际证据）：{"groups":[{"canonical":"甲","aliases":["戴帽人"],'
          '"source_refs":["F1.e2","F3.e1"]}]}；无可靠同一身份写{"groups":[]}。')
    service = create_service()
    feedback = ""
    for attempt in range(2):
        budget.record_logical("actor_identity_review")
        budget.consume("actor_identity_review")
        with call_phase("step01_v2_actor_identity_review"):
            result = service.generate(TextGenerationRequest(
                system_prompt="你是独立的原文证据语义复核者，不编写剧本，只返回指定JSON实例。",
                user_prompt=prompt + feedback, model=model, json_schema=review_schema, max_tokens=8000,
                timeout_sec=180, temperature=0.1, reasoning_effort="none"))
        try:
            if not result.success or result.truncated or not result.call_id:
                _fail("Independent actor identity review failed or lacks a complete call record")
            try:
                answer = json.loads(result.text)
            except (TypeError, ValueError) as exc:
                raise SpatialIrError("ACTOR_IDENTITY_PROOF_INVALID", "actor_identity_contract",
                                     "Independent actor identity review returned malformed JSON") from exc
            return bind_identity_review_refs(answer, call_id=result.call_id, plan=plan, novel_text=novel_text)
        except SpatialIrError as exc:
            if attempt or not budget.has_remaining():
                raise
            # Correct the specific protocol/evidence failure, never salvage an
            # unapproved alias group or count a failed response as approval.
            feedback = ("\n上一份身份复核未通过：" + str(exc) + "。重新按完整原文及locked_source_catalog核对，"
                        "只返回严格三字段JSON。没有可靠证据的组不列出；不能漏source_refs，不抄原文或编造编号。"
                        "\n上一份输出（仅供定位格式错误，不是可信证据）："
                        + str(result.text or "")[:2000])


def project_actor_roster(characters, aliases):
    """One canonical portrait/voice registry row per physical actor.

    Frame layout and source IR retain their actual historical labels. Consumers
    already resolve explicit characters[].aliases, not a guessed name match.
    """
    projected = deepcopy(characters)
    for row in projected:
        name = row["identifier"]
        resolved = aliases.get(name)
        if resolved is None:
            continue
        canonical = resolved["canonical_name"]
        row["identifier"] = canonical
        row["aliases"] = sorted(alias for alias, item in aliases.items()
                                if item["actor_id"] == resolved["actor_id"] and alias != canonical)
    return projected
