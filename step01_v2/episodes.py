"""V2 chapter planning and verified, serial execution through the Step01 CLI."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import re
import subprocess
import sys
from uuid import uuid4

from shared import paths, presentation_contract
from shared.config import resolve_novel_file
from shared.plan_cache import plan_digest
from step01_script_gen import episode_split as split
from step01_script_gen.chapter_handoff import episode_index_of, prior_chapter_dir
from .authoring import authoring_voice_index


def _read(path):
    obj = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(obj, dict):
        raise ValueError(f"Invalid episode record: {path}")
    return obj


def _view(plan):
    view, errors = presentation_contract.view_from_plan(plan)
    if errors:
        raise ValueError(f"Invalid episode projection: {errors}")
    return view


def _verify_episode_voice_and_beats(base, spec, plan, *, parent_view=None, child_view=None, projected_uids=None):
    """Verify voice_contract, parent_beats, event projection, and beat parity for one episode."""
    parent = parent_view if parent_view is not None else _view(base)
    view = child_view if child_view is not None else _view(plan)
    beats = parent["beats"]
    positions = {beat["uid"]: i for i, beat in enumerate(beats, 1)}
    if "voice_contract" in base and (
        plan.get("voice_contract") != base["voice_contract"]
        or (plan.get("episode_context") or {}).get("parent_beats") != spec["beat_uids"]
    ):
        raise ValueError("Episode voice contract changed")
    if (view["frozen_events"] != spec["events"]
            or spec["events"] != [parent["frozen_events"][i] for i in spec["event_indices"]]):
        raise ValueError("Episode event projection changed")
    local = {}
    order = []
    for index, (uid, beat) in enumerate(zip(spec["beat_uids"], view["beats"], strict=True), 1):
        if projected_uids is not None:
            if uid in projected_uids:
                raise ValueError(f"Duplicate episode beat: {uid}")
            projected_uids.add(uid)
        key = uid if uid in positions else re.sub(r"_s[0-9]+$", "", uid)
        if key not in positions:
            raise ValueError(f"Episode beat changed: {uid}")
        pos = positions[key]
        if any(beat.get(k) != beats[pos - 1].get(k) for k in ("text", "purpose", "evidence")):
            raise ValueError(f"Episode beat changed: {uid}")
        local[index] = pos
        order.append(pos)
    return view, local, order


def verify_partition(base, schedule, subplans):
    """Compare projected content after mapping local beat numbers back to the parent."""
    parent = _view(base)
    beats = parent["beats"]
    positions = {beat["uid"]: i for i, beat in enumerate(beats, 1)}
    facts = {f["uid"]: f for f in parent["frozen_facts"]}
    seen_facts = set()
    # Voice evidence can be cut at an episode boundary, but it must reconstruct
    # the exact chapter evidence, including punctuation, in playback order.
    locked = base.get("evidence_locked") is True
    locks = base["fact_locks"] if locked else {}
    voice_locks = {uid: lock for uid, lock in locks.items() if lock["carrier_mode"] == "voice"}
    parent_voice_ids = {}
    if locked:
        from step01_script_gen.lightweight_plan_two_stage import render_locked_evidence

        for row in authoring_voice_index(base):
            parent_voice_ids[tuple(row["beats"])] = base["speech"]["voices"][row["id"]]["unit_uid"]
    fragments = {uid: [] for uid in voice_locks}
    order = []
    projected_uids = set()
    voices = []
    events = []

    def signature(row):
        return row["kind"], row["speaker_name"], row["delivery"]

    for spec, plan in zip(schedule["episodes"], subplans, strict=True):
        view, local, ep_order = _verify_episode_voice_and_beats(
            base, spec, plan, parent_view=parent, projected_uids=projected_uids,
        )
        events.extend(spec["event_indices"])
        order.extend(ep_order)
        for f in view["frozen_facts"]:
            if f["uid"] in facts:
                uid = f["uid"]
                if uid in voice_locks:
                    lock = plan.get("fact_locks", {}).get(uid, {})
                    if (lock.get("carrier_mode") != "voice" or f["claim"] != facts[uid]["claim"]
                            or not lock.get("evidence_spans")
                            or f["evidence"] != render_locked_evidence(lock["evidence_spans"])):
                        raise ValueError(f"Episode fact changed: {uid}")
                    fragments[uid].extend(lock["evidence_spans"])
                elif facts[uid] != f:
                    raise ValueError(f"Episode fact changed: {f['uid']}")
                seen_facts.add(f["uid"])
        for row in authoring_voice_index(plan):
            location = tuple(local[b] for b in row["beats"])
            if locked:
                child_uid = plan["speech"]["voices"][row["id"]]["unit_uid"]
                if parent_voice_ids.get(location) != re.sub(r"_s[0-9]+$", "", child_uid):
                    raise ValueError(f"Episode voice identity changed: {child_uid}")
            voices.append((location, signature(row), row["text"]))
    for uid, lock in voice_locks.items():
        if "".join(fragments[uid]) != "".join(lock["evidence_spans"]):
            raise ValueError(f"Episode fact changed: {uid}")
    if (seen_facts != facts.keys() or sorted(set(order)) != list(positions.values())
            or order != sorted(order) or events != sorted(events)
            or sorted(set(events)) != list(range(len(parent["frozen_events"])))):
        raise ValueError("Incomplete episode coverage or out-of-order events")
    # A long single beat may have legally split parts. Concatenate only within
    # its original beat, retaining delivery, speaker and every spoken character.
    for row in authoring_voice_index(base):
        key = (tuple(row["beats"]), signature(row))
        parts = [text for loc, sig, text in voices if (loc, sig) == key]
        if not parts or "".join(parts) != row["text"]:
            raise ValueError(f"Episode speech changed: {row['id']}")
        voices = [v for v in voices if v[:2] != key]
    if voices:
        raise ValueError("Unexpected speech in episode projection")


def verify_narration_episode_partition(plan, novel, partition):
    """Prove a no-spoken child is an exact member of a complete Route A partition.

    The proof is recomputed from objects supplied by the scheduler, not a flag
    in the model plan. No pure-visual child or arbitrary local subsection is
    enabled by this contract.
    """
    base, schedule, children = partition
    if not split.route_a_narration_subset_parent(base, novel):
        raise ValueError("No-spoken episode requires a verified Route A parent")
    if (not isinstance(plan.get("dialogue_lines"), list) or plan["dialogue_lines"]
            or not plan.get("narration_lines") or not plan.get("shot_beats")):
        raise ValueError("No-spoken episode requires nonempty frozen narration and beats")
    specs = schedule.get("episodes") or []
    from shared.config import episode_split_settings
    bounds = episode_split_settings()
    if (schedule.get("novel_sha256") != split._novel_sha256(novel)
            or schedule.get("over_max_count_cap") or len(specs) != len(children)
            or schedule.get("episode_count") != len(specs)
            or not 1 < len(specs) <= bounds["max_count"]):
        raise ValueError("Invalid no-spoken episode chapter partition")
    for idx, spec in enumerate(specs, 1):
        if (spec.get("episode_index") != idx or not spec.get("beat_uids")
                or not 0 < float(spec.get("est_sec") or 0) <= float(bounds["hard_max_sec"])):
            raise ValueError("Invalid no-spoken episode capacity or scope")
        if spec.get("plan_sha256") is not None and spec["plan_sha256"] != plan_digest(children[idx-1]):
            raise ValueError("No-spoken episode partition digest changed")
    saved_bounds = schedule.get("bounds") or {}
    hard = float(saved_bounds.get("hard_max_sec") or 0)
    count = int(saved_bounds.get("max_count") or 0)
    if not 0 < hard <= float(bounds["hard_max_sec"]) or not 1 <= count <= bounds["max_count"]:
        raise ValueError("No-spoken episode partition bounds changed")
    expected = split.plan_episodes(
        novel, base, comfort_sec=saved_bounds.get("target_comfort_sec"),
        hard_max_sec=hard, min_sec=saved_bounds.get("min_sec"), max_count=count,
    )
    if (expected["over_max_count_cap"] or expected["episode_count"] != len(specs)
            or [{k: v for k, v in spec.items() if k != "plan_sha256"} for spec in specs] != expected["episodes"]):
        raise ValueError("No-spoken episode partition differs from deterministic packing")
    context = plan.get("episode_context") or {}
    idx = context.get("episode_index")
    if (type(idx) is not int or not 1 <= idx <= len(specs)
            or context.get("episode_count") != len(specs) or plan != children[idx-1]):
        raise ValueError("No-spoken episode not exact partition member")
    verify_partition(base, schedule, children)
    return True


def load_narration_episode_partition(directory, plan, identity, novel, prior_revision):
    """Rebuild the entire saved parent partition before admitting a child."""
    verify_child(directory, plan, identity, split._novel_sha256(novel), prior_revision)
    schedule = read_schedule(directory.parent)
    if schedule is None:
        raise ValueError("Missing frozen Route A episode partition")
    parent = schedule["v2"]["plan"]
    specs = schedule["episodes"]
    children = [split.build_episode_subplan(parent, spec, novel, episode_count=len(specs)) for spec in specs]
    _place_handoffs(parent, schedule, children)
    if any(spec.get("plan_sha256") != plan_digest(child) for spec, child in zip(specs, children, strict=True)):
        raise ValueError("Frozen episode partition reconstruction mismatch")
    return parent, schedule, children


def _place_handoffs(base, schedule, plans):
    if "required_handoffs" not in base:
        return
    beats = _view(base)["beats"]
    locations = {uid: (i, j) for i, spec in enumerate(schedule["episodes"])
                 for j, uid in enumerate(spec["beat_uids"], 1)}

    def locate(ref):
        if type(ref) is not int or not 1 <= ref <= len(beats) or beats[ref - 1]["uid"] not in locations:
            raise ValueError(f"Missing or split handoff beat: {ref}")
        return locations[beats[ref - 1]["uid"]]

    if not isinstance(base["required_handoffs"], list):
        raise ValueError("Invalid required_handoffs")
    # plan_from_view retains plan_basis extras with their chapter-wide indices.
    for plan in plans:
        plan.pop("required_handoffs", None)
    for goal in deepcopy(base["required_handoffs"]):
        index, goal["beat_ref"] = locate(goal["beat_ref"])
        if "allow_followup_placement" in goal:
            follow = goal["allow_followup_placement"]
            other, follow["beat_ref"] = locate(follow["beat_ref"])
            if other != index:
                raise ValueError("Handoff and follow-up placement cross an episode boundary")
        plans[index].setdefault("required_handoffs", []).append(goal)


def frozen_schedule_max_count(schedule):
    """A saved count is binding, not permission to exceed the current scope."""
    from shared.config import episode_split_settings

    count = (schedule.get("bounds") or {}).get("max_count")
    if type(count) is not int or not 1 <= count <= episode_split_settings()["max_count"]:
        raise ValueError("Frozen chapter episode count exceeds configured chapter scope")
    return count


def prepare_episodes(base, novel, identity, prior_revision, *, max_count=None):
    from step01_script_gen import plan_voice_route as vr2
    from .production import admit_production_plan

    if isinstance(base, dict) and isinstance(base.get("voice_contract"), dict):
        order_issues = vr2.check_contract_event_order(base["voice_contract"])
        if order_issues:
            raise ValueError(
                f"Episode voice contract event order infeasible: {order_issues[0][0]}: {order_issues[0][2]}"
            )
    schedule = split.plan_episodes(novel, base, max_count=max_count)
    count = schedule["episode_count"]
    if schedule["over_max_count_cap"] or count > schedule["bounds"]["max_count"]:
        raise ValueError(f"Episode count exceeds configured maximum: {count}")
    if count == 1:
        return schedule, []
    plans = []
    for spec in schedule["episodes"]:
        if spec["est_sec"] > schedule["bounds"]["hard_max_sec"]:
            raise ValueError(f"Episode exceeds hard limit: {spec['episode_index']}")
        plans.append(split.build_episode_subplan(base, spec, novel, episode_count=count))
    _place_handoffs(base, schedule, plans)
    verify_partition(base, schedule, plans)
    for spec, plan in zip(schedule["episodes"], plans, strict=True):
        admission = {}
        if (not plan.get("dialogue_lines") and plan.get("narration_lines")
                and split.route_a_narration_subset_parent(base, novel)):
            admission["episode_partition"] = (base, schedule, plans)
        admit_production_plan(plan, novel, expected_scope={**identity, "chapter": identity["chapter_index"]},
                              **admission)
        spec["plan_sha256"] = plan_digest(plan)
    schedule["v2"] = {"identity": identity, "plan": base, "plan_sha256": plan_digest(base),
                      "prior_handoff_revision": prior_revision}
    return schedule, plans


def read_schedule(directory):
    path = directory / paths.EPISODE_PLAN_FILENAME
    if not path.exists():
        return None
    schedule = _read(path)
    if "v2" not in schedule:
        if schedule.get("episode_count") == 1:
            return None
        raise ValueError(f"Refusing to overwrite an unrelated episode plan: {path}")
    parent = schedule["v2"]
    if not isinstance(parent.get("plan"), dict) or plan_digest(parent["plan"]) != parent.get("plan_sha256"):
        raise ValueError("Invalid frozen episode parent plan")
    return schedule


def verify_child(directory, plan, identity, novel_digest, prior_revision):
    index = episode_index_of(directory)
    context = (plan or {}).get("episode_context") or {}
    if index is None:
        if context:
            raise ValueError("Episode subplan cannot be published at chapter scope")
        return
    if (type(context.get("episode_index")) is not int or context["episode_index"] != index
            or type(context.get("episode_count")) is not int or not 1 <= index <= context["episode_count"]):
        raise ValueError(f"Missing or mismatched episode subplan: {directory}")
    path = directory.parent / paths.EPISODE_PLAN_FILENAME
    schedule = _read(path)
    if plan.get("evidence_locked") is True and "v2" not in schedule:
        raise ValueError("Missing V2 episode plan binding")
    specs = schedule.get("episodes")
    if (not isinstance(specs, list) or len(specs) != context["episode_count"]
            or not isinstance(specs[index - 1], dict)):
        raise ValueError("Invalid episode schedule or position")
    spec = specs[index - 1]
    if (schedule["episode_count"] != context["episode_count"] or schedule["novel_sha256"] != novel_digest
            or any(context.get(k) != spec[k] for k in ("episode_index", "event_indices", "events"))):
        raise ValueError("Episode source or position mismatch")
    if "v2" in schedule:
        parent = schedule["v2"]
        if (parent["identity"] != identity or plan_digest(parent["plan"]) != parent["plan_sha256"]
                or schedule["episodes"][index - 1]["plan_sha256"] != plan_digest(plan)
                or (index == 1 and parent["prior_handoff_revision"] != prior_revision)):
            raise ValueError("Episode plan binding mismatch")
        _verify_episode_voice_and_beats(parent["plan"], spec, plan)
        if index > 1:
            previous = prior_chapter_dir(directory)
            if _verified_revision(previous, schedule["episodes"][index - 2]["plan_sha256"]) != prior_revision:
                raise ValueError("Episode predecessor changed")


def verify_published_episode(directory, plan, handoff):
    from .production import DIRECTOR_HANDOFF_FILENAME

    schedule = _read(directory.parent / paths.EPISODE_PLAN_FILENAME)
    index = episode_index_of(directory)
    context = plan.get("episode_context") or {}
    if plan.get("evidence_locked") is True and "v2" not in schedule:
        raise ValueError("Missing V2 episode plan binding")
    if (context.get("episode_index") != index or context.get("episode_count") != schedule["episode_count"]
            or handoff != _read(directory / DIRECTOR_HANDOFF_FILENAME)):
        raise ValueError(f"Invalid published episode: {directory}")
    if "v2" in schedule:
        spec = schedule["episodes"][index - 1]
        if (spec["episode_index"] != index or spec["plan_sha256"] != plan_digest(plan)
                or _read(directory / paths.EPISODE_SUBPLAN_FILENAME) != plan):
            raise ValueError(f"Stale published episode: {directory}")


def _verified_revision(directory, digest, capacity_requirements=None):
    from .production import load_prior_handoff_context

    ctx = load_prior_handoff_context(directory)
    if ctx["mode"] != "v2" or plan_digest(ctx["prior_plan"]) != digest:
        raise ValueError(f"Episode commit does not match its bound plan and handoff: {directory}")
    if capacity_requirements:
        from .chapter_capacity import capacity_issues, capacity_with_scoped_reveals, region_arrival_issues
        from .visual_actor_obligations import load_visual_actor_obligations
        index = episode_index_of(directory)
        plan, source = ctx["prior_plan"], ctx["prior_source"]
        script = _read(directory / "script_result.json")
        ledger = paths.chapter_runtime_dir_at(directory) / "step01_calls.jsonl"
        capacity_requirements = capacity_with_scoped_reveals(capacity_requirements, plan, source.get("actor_identity_contract"), index, ledger)
        from .actor_identity import base_identity_proof, bind_scoped_identity_proof
        source_proof = source.get("actor_identity_contract")
        rebuilt = bind_scoped_identity_proof(base_identity_proof(source_proof), plan, capacity_requirements, index)
        if rebuilt != source_proof:
            raise ValueError(f"Scoped speaker identity proof does not match independently archived review: {directory}")
        issues = capacity_issues(source, capacity_requirements, index)
        issues.extend(region_arrival_issues(source, script, plan, capacity_requirements, index,
                                            visual_actor_obligations=load_visual_actor_obligations(directory, plan),
                                            review_ledger=paths.chapter_runtime_dir_at(directory) / "step01_calls.jsonl"))
        if issues:
            raise ValueError(f"Committed episode does not satisfy current chapter region/capacity proof: {directory}: {issues}")
    return ctx["prior_handoff_revision"]


def usage_path(directory):
    return paths.chapter_runtime_dir_at(directory) / "episode_usage.json"


def _charge_child(budget, guard, usage, run_id):
    if usage.get("run_id") != run_id:
        raise ValueError("Missing current episode usage")
    counts = usage["counts"]
    if counts.keys() != budget.counts.keys() or any(type(v) is not int or v < 0 for v in counts.values()):
        raise ValueError("Invalid episode call counters")
    for kind, amount in counts.items():
        for _ in range(amount):
            budget.consume(kind, detail=run_id)
    if guard is not None:
        for key in ("logical_calls", "http_attempts", "responses_received"):
            totals = getattr(guard, key)
            for phase, amount in usage["outbound_guard"][key].items():
                if type(amount) is not int or amount < 0:
                    raise ValueError("Invalid episode outbound counters")
                totals[phase] = totals.get(phase, 0) + amount


def ensure_identity_review(directory, schedule, novel, budget, *, prior_actors=None, prior_identity_context=None):
    """Review the exact admitted chapter after its schedule is safely frozen."""
    plan = schedule["v2"]["plan"]
    if (plan.get("lightweight_plan") or {}).get("route") != "two_stage_v2":
        return None
    from .actor_identity import (bind_identity_lineage, load_identity_proof, prior_identity_review_candidates,
                                 proof_path, require_prior_alias_review, review_actor_identities, verify_identity_lineage)
    from shared.json_io import atomic_dump_json

    candidates = prior_identity_review_candidates(prior_identity_context, plan, novel)
    proof = load_identity_proof(directory, plan, novel)
    if proof is None:
        proof = review_actor_identities(plan, novel, budget=budget, prior_actors=prior_actors,
                                        review_candidates=candidates)
        proof = bind_identity_lineage(proof, plan, prior_identity_context)
        atomic_dump_json(proof_path(directory, plan), proof, ensure_ascii=False, indent=2)
    require_prior_alias_review(proof, candidates)
    return verify_identity_lineage(proof, plan, prior_identity_context)


def dispatch(directory, schedule, plans, novel, budget, guard, child_options, *, prior_actors=None,
             prior_identity_context=None):
    from .production import DIRECTOR_HANDOFF_FILENAME, _outbound_guard_snapshot

    parent = schedule["v2"]
    identity = parent["identity"]
    chapter, book = identity["chapter_index"], identity["book_index"]
    path = paths.episode_plan_file(chapter, book)
    if guard is not None and (guard.phase_logical or guard.phase_attempts or guard._transport is not None):
        raise ValueError("Cannot bypass an in-process transport or per-phase guard in episode subprocesses")
    if path.parent.resolve() != directory.resolve() or paths.book_name() != identity["book_name"]:
        raise ValueError("Episode output differs from active run scope")
    existing = read_schedule(directory)
    if existing is not None and existing != schedule:
        raise ValueError("Episode plan, scope, configuration or prior revision changed")
    for index, plan in enumerate(plans, 1):
        ep = paths.episode_dir(index, chapter=chapter, book=book)
        if ep.resolve().parent != directory.resolve() or ep.resolve().name != ep.name:
            raise ValueError(f"Invalid episode output: {ep}")
        sub = ep / paths.EPISODE_SUBPLAN_FILENAME
        if sub.exists() and _read(sub) != plan:
            raise ValueError(f"Conflicting episode subplan: {sub}")
        if (ep / paths.STEP01_COMMIT_FILENAME).exists() and (not sub.is_file() or not existing):
            raise ValueError(f"Episode commit without bound subplan: {ep}")
    if not existing:
        split.write_episode_plan(path, schedule)
    identity_proof = ensure_identity_review(directory, schedule, novel, budget, prior_actors=prior_actors,
                                            prior_identity_context=prior_identity_context)
    capacity_requirements = None
    if identity_proof is not None:
        from .chapter_capacity import capacity_requirements_with_aliases, ensure_capacity_review
        capacity_proof = ensure_capacity_review(directory, schedule, novel, budget, identity_proof)
        capacity_requirements = capacity_requirements_with_aliases(directory, schedule, capacity_proof)
    results = []

    def run(index, sub, plan, argv, env):
        ep = sub.parent
        manifest = ep / paths.STEP01_COMMIT_FILENAME
        prior_status = _read(manifest)["status"] if manifest.exists() else None
        if prior_status not in (None, "BLOCK", "COMMITTED"):
            raise ValueError(f"Unrecognized episode commit: {manifest}")
        reused = prior_status == "COMMITTED"
        if not reused and (ep / "step01_adoption.json").exists():
            raise ValueError(f"Episode adoption receipt without valid commit: {ep}")
        if not reused:
            limits = [budget.remaining]
            if guard is not None:
                limits.extend([guard.remaining_attempts(), guard.remaining_logical()])
            remaining = min((v for v in limits if v is not None), default=None)
            if remaining is not None:
                if remaining <= 0:
                    raise RuntimeError(f"Chapter call budget exhausted before episode {index}")
                env["STEP01_V2_MAX_TOTAL_CALLS"] = str(remaining)
            if not sub.exists():
                split.write_episode_plan(sub, plan)
            run_id = uuid4().hex
            env.update(child_options, STEP01_RUN_ID=run_id, STEP01_ENGINE="v2", STEP01_V2_ANALYZE_SCENES="0")
            proc = subprocess.run(argv, env=env, check=False)
            if not usage_path(ep).is_file():
                raise RuntimeError(f"Episode {index} exited {proc.returncode} without usage report")
            usage = _read(usage_path(ep))
            _charge_child(budget, guard, usage, run_id)
            if proc.returncode:
                return proc.returncode
        committed = _read(manifest)
        if not reused and committed.get("run_id") != run_id:
            raise ValueError(f"Unexpected episode commit run: {ep}")
        previous = results[-1]["revision"] if results else parent["prior_handoff_revision"]
        if committed.get("prior_handoff_revision", "") != previous:
            raise ValueError(f"Stale episode predecessor: {ep}")
        revision = (_verified_revision(ep, plan_digest(plan), capacity_requirements) if capacity_requirements
                    else _verified_revision(ep, plan_digest(plan)))
        results.append({"episode_index": index, "revision": revision, "reused": reused,
                        "chapter_dir": str(ep), "plan_sha256": plan_digest(plan)})
        return 0

    split.dispatch_split_episodes(
        schedule, parent["plan"], novel, ep_plan_path=path, chapter=chapter, book=book,
        novel_file=resolve_novel_file(), python_exe=sys.executable, presentation_mode=schedule["mode"],
        prepared_subplans=plans, episode_runner=run,
    )
    last = results[-1]
    return {"status": "COMMITTED", "episode_count": len(results), "episodes": results,
            "revision": last["revision"], "plan_sha256": parent["plan_sha256"],
            "episode_plan_path": str(path), "call_counters": budget.snapshot(),
            "outbound_guard": _outbound_guard_snapshot(guard), "next_handoff_ready": True,
            "next_handoff_path": str(Path(last["chapter_dir"]) / DIRECTOR_HANDOFF_FILENAME)}
