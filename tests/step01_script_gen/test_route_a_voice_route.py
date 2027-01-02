"""Offline opt-in Route A v2 through the shared runner, projection and admission."""
import copy
import json

import pytest

from shared.plan_cache import plan_digest
from step01_script_gen import lightweight_plan as lw
from step01_script_gen import lightweight_plan_two_stage as lpt
from step01_script_gen import plan_voice_route as route
from step01_v2 import episodes, production
from tests.step01_script_gen.test_r12_routeA_batch2_two_stage_runner import _Svc, _three_episode_payload

pytestmark = pytest.mark.v2_request


@pytest.fixture
def records(monkeypatch):
    monkeypatch.setenv(lpt.TWO_STAGE_ENV, "1")
    monkeypatch.setenv(route.ENV, "1")
    log = []
    monkeypatch.setattr("step01_script_gen.outline.round_archive_writer", lambda: log.append)
    return log


def _ids(novel):
    menu = lpt._source_menu(novel, 15)[1]
    return {novel[i:j]: ref for ref, (i, j) in menu.items()}


def _case():
    action = ("值班员绕过正门旁堆放的木箱，沿着狭窄的走道来到入口，"
              "把记录着本周所有出入时间和复核程序的告示牌从柜台后搬到门外，"
              "小心地扶住底座，再用一根铁链将它牢牢固定在门前的木桩上。")
    speech = "只有复核完成后才能放行。"
    history = "此前从未有船获准通行。"
    novel = action + "值班员重申：“" + speech + "”" + history
    ids = _ids(novel)
    first = dict(
        characters=["值班员"], events=[dict(id="E1", summary="值班员挂牌并重申放行条件。", kind="推进")],
        fatal_victims=[],
        facts=[dict(id="F", event_id="E1", claim="值班员挂牌强调复核后才可通行，此前从未有船获准。",
                    source_ids=[ids[action], ids[speech], ids[history]], requirements=[
                        dict(id="A", statement="值班员挂牌。", anchor_id=ids[action], delivery="visual", speaker=""),
                        dict(id="B", statement="值班员强调复核后才放行。", anchor_id=ids[speech],
                             delivery="spoken", speaker="值班员"),
                        dict(id="C", statement=history, anchor_id=ids[history], delivery="narration", speaker=""),
                    ])],
        voice_picks=[dict(requirement_id="C", source_id=ids[history]),
                     dict(requirement_id="B", source_id=ids[speech])])
    beats = [dict(event_id="E1", text=body, purpose=purpose, source_id=ids[source], voice_id=voice,
                  visual_ids=vis, fatal_victims=[])
             for body, purpose, source, voice, vis in [
                 ("值班员把告示牌固定在木桩上。", "挂牌", action, "", ["A"]),
                 ("值班员指着告示开口。", "重申通行条件", speech, "V1", []),
                 ("门外的船只停在原地。", "交代过往通行情况", history, "V2", []),
             ]]
    return novel, first, dict(unsupported_fact_ids=[], shot_beats=beats, end_hook="", hook_voice_ids=[])


def _run(novel, *answers, **kwargs):
    service = _Svc(answers)
    res = lw.generate_lightweight_outline_result(novel, service=service, **kwargs)
    return res, service


def test_fresh_production_plan_budget_and_preset_readback(records, tmp_path, monkeypatch):
    novel, first, second = _case()
    budget = production.CallBudget(max_total_calls=2)
    svc = _Svc([first, second])
    bundle = production.prepare_frozen_plan(novel, service=svc, budget=budget)
    assert bundle["admitted"] and budget.total_model_calls == len(svc.requests) == 2
    assert budget.counts["lightweight_plan"] == 2
    path = tmp_path / "chapter.json"
    path.write_text(json.dumps(bundle["plan"], ensure_ascii=False), encoding="utf8")
    monkeypatch.delenv(route.ENV)
    restored = production.prepare_frozen_plan(
        novel, preset_plan_path=path, expected_plan_sha256=bundle["plan_sha256"],
        expected_novel_sha256=bundle["novel_sha256"], service=svc, budget=budget,
    )
    assert restored["voice_index"] == bundle["voice_index"] and budget.total_model_calls == 2
    monkeypatch.setenv(route.ENV, "1")
    limited = _Svc([first])
    with pytest.raises(ValueError, match="planning_budget_insufficient"):
        production.prepare_frozen_plan(novel, service=limited, budget=production.CallBudget(1))
    assert len(limited.requests) == 0


def test_nested_wire_examples_and_misplaced_requirements(records):
    for prompt, schema in ((route.FACT_PROMPT, route.FACT_SCHEMA), (route.BEAT_PROMPT, route.BEAT_SCHEMA)):
        route._shape(json.loads(prompt[prompt.index("{"):]), schema["schema"], "example")
    novel, first, second = _case()
    flat = copy.deepcopy(first)
    flat["requirements"] = flat["facts"][0].pop("requirements")
    result, svc = _run(novel, flat, flat)
    assert not result["executable"] and svc.schemas == [route.FACT_SCHEMA["name"]] * 2
    feedback = svc.requests[1].user_prompt.split("上一轮未通过项")[-1]
    assert "多余stage1.requirements" in feedback and "缺少 stage1.facts[0].requirements" in feedback
    assert "上一轮候选" not in feedback and "语义" in feedback
    result, svc = _run(novel, flat, first, second)
    assert result["executable"] and len(svc.requests) == 3


@pytest.mark.parametrize("stage", [1, 2])
def test_nested_field_error_paths(records, stage):
    novel, first, second = _case()
    bad = copy.deepcopy(first if stage == 1 else second)
    if stage == 1:
        row = bad["facts"][0]["requirements"][1]
        path = "stage1.facts[0].requirements[1]."
        name = "anchor_id"
    else:
        row = bad["shot_beats"][1]
        path = "stage2.shot_beats[1]."
        name = "voice_id"
    row["wrong"] = row.pop(name)
    answers = [bad, first, second] if stage == 1 else [first, bad, second]
    result, svc = _run(novel, *answers)
    assert result["executable"]
    feedback = svc.requests[stage].user_prompt
    assert "缺少" + path + name in feedback and "多余" + path + "wrong" in feedback


def test_entry_voice_lock_and_source_projection(records):
    novel, first, second = _case()
    result, svc = _run(novel, first, second)
    assert result["executable"], result["failure"]
    assert svc.schemas == [route.FACT_SCHEMA["name"], route.BEAT_SCHEMA["name"]]
    assert "dialogue_lines" not in json.dumps(svc.requests[1].json_schema)
    assert len(route.FACT_PROMPT) < 1800 and len(route.BEAT_PROMPT) < 2200
    plan = result["plan"]
    assert plan["lightweight_plan"]["route"] == route.ROUTE
    lock = plan["voice_contract"]["lock"]
    assert lock == records[1]["plan_in"]["voice_lock"]
    assert len(lock["facts"]) == 1 and len(lock["units"]) == 2
    assert [u["locked_unit_uid"] for u in plan["voice_units"]] == [u["unit_uid"] for u in lock["units"]]
    assert plan["dialogue_lines"] == ["只有复核完成后才能放行。"]
    assert plan["fact_uids"] == ["f01", "f02", "f03"]
    assert lpt._estimate_duration(plan["fact_locks"]["f01"]["evidence_spans"][0]) > 15
    assert production.admit_production_plan(json.loads(json.dumps(plan)), novel,
                                           expected_plan_sha256=plan_digest(plan))["admitted"]
    for key in ["voice_contract", "voice_units", "route", "fact", "voice", "beat"]:
        bad = copy.deepcopy(plan)
        if key == "voice_contract":
            del bad[key]
        elif key == "voice_units":
            bad[key][0]["locked_unit_uid"] = "changed"
        elif key == "route":
            bad["lightweight_plan"]["route"] = "two_stage_v1"
        elif key == "fact":
            bad["voice_contract"]["stage1"]["facts"][0]["claim"] = "改写"
        elif key == "voice":
            bad["voice_contract"]["lock"]["units"][0]["speaker"] = "访客"
            bad["lightweight_plan"]["voice_lock_sha256"] = plan_digest(bad["voice_contract"])
        else:
            bad["shot_beats"][1] = bad["shot_beats"][0]
        assert plan_digest(bad) != plan_digest(plan)
        with pytest.raises(ValueError):
            production.admit_production_plan(bad, novel)


@pytest.mark.parametrize("case", ["missing", "unknown", "wrong_span", "wrong_speaker", "bad_anchor"])
def test_reject_before_fill(records, case):
    novel, first, _ = _case()
    if case == "missing":
        first["voice_picks"].pop()
    elif case == "unknown":
        first["facts"][0]["source_ids"][0] = "@9999"
    elif case == "wrong_span":
        first["voice_picks"][1]["source_id"] = first["voice_picks"][0]["source_id"]
    elif case == "wrong_speaker":
        first["facts"][0]["requirements"][1]["speaker"] = "旁人"
    else:
        first["facts"][0]["requirements"][2]["anchor_id"] = "@9999"
    result, svc = _run(novel, first, first)
    assert not result["executable"] and svc.schemas == [route.FACT_SCHEMA["name"]] * 2


@pytest.mark.parametrize("case", ["missing", "duplicate", "wrong_id", "visual", "rewrite", "review"])
def test_binding_only_retry_and_semantic_stop(records, case):
    novel, first, second = _case()
    bad = copy.deepcopy(second)
    if case == "missing":
        bad["shot_beats"].pop()
    elif case == "duplicate":
        bad["shot_beats"][-1]["voice_id"] = "V1"
    elif case == "wrong_id":
        bad["shot_beats"][1]["voice_id"] = "V9"
    elif case == "visual":
        bad["shot_beats"][0]["source_id"] = bad["shot_beats"][1]["source_id"]
    elif case == "rewrite":
        bad["dialogue_lines"] = ["请通行"]
    else:
        bad["unsupported_fact_ids"] = ["F"]
    result, svc = _run(novel, first, bad, second)
    if case == "review":
        assert not result["executable"] and len(svc.requests) == 2
        assert "voice_contract_unsupported" in result["acceptance"]["codes"]
    else:
        assert result["executable"], result["failure"]
        assert len(svc.requests) == 3 and records[1]["plan_in"] == records[2]["plan_in"]


def _multi():
    novel, first, second = _three_episode_payload()
    ids = _ids(novel)
    first["voice_picks"] = []
    for i, fact in enumerate(first["facts"], 1):
        source, = fact.pop("evidence_spans")
        del fact["carrier_mode"]
        uid = f"R{i}"
        speaker = next(b["speaker"] for b in second["shot_beats"] if b["carrier"] == f"台词{i}")
        fact.update(source_ids=[ids[source]], requirements=[dict(
            id=uid, statement=fact["claim"], delivery="spoken", speaker=speaker, anchor_id=ids[source])])
        first["voice_picks"].append(dict(requirement_id=uid, source_id=ids[source]))
    beats = []
    victim_source = {}
    for i, b in enumerate(second["shot_beats"], 1):
        source = b["source"]
        voice = ""
        if b["speaker"]:
            voice = "V" + b["carrier"][2:]
            source = second["dialogue_lines"][int(voice[1:]) - 1]
        victims = [x["name"] for x in second["beat_fatal_victims"] if x["beat_index"] == i]
        for vname in victims:
            victim_source.setdefault(vname, ids[source])
        beats.append(dict(event_id=b["event_id"], source_id=ids[source], text=b["text"],
                          purpose=b["purpose"], voice_id=voice, visual_ids=[], fatal_victims=victims))
    first["fatal_victims"] = [
        dict(fv, evidence_id=victim_source.get(fv["name"], ""), flashback_evidence_id="")
        for fv in first.get("fatal_victims") or []
    ]
    return novel, first, dict(shot_beats=beats, unsupported_fact_ids=[], end_hook="", hook_voice_ids=[])


@pytest.mark.parametrize("delivery", ["spoken", "inner_monologue"])
@pytest.mark.parametrize("fix_pick", [False, True])
def test_atomic_quote_pick_feedback_and_split_recovery(records, delivery, fix_pick):
    novel, first, second = _case()
    bad = copy.deepcopy(first)
    visual, spoken, history = bad["facts"][0]["requirements"]
    action, speech = visual["anchor_id"], spoken["anchor_id"]
    spoken.update(delivery=delivery, anchor_id=action, statement=visual["statement"] + spoken["statement"])
    bad["facts"][0]["requirements"].remove(visual)
    bad["voice_picks"].pop(0)
    if not fix_pick:
        bad["voice_picks"][0]["source_id"] = action
    before = copy.deepcopy(bad)
    result, svc = _run(novel, bad, first, second, semantic_reviewer=lambda packet: [])
    assert result["executable"] and bad == before
    codes = [p["code"] for p in records[0]["problems_out"]]
    expected = ["voice_missing_anchor" if fix_pick else "voice_quote_missing", "voice_requirement_missing"]
    assert codes[:2] == expected
    if not fix_pick:
        assert "voice_unrepresentable" in codes[2:]
    else:
        assert codes == expected
    retry = svc.requests[1].user_prompt.split("[voice_", 1)[1]
    assert "requirement_id=B" in retry and "锚点在引语外" in retry
    assert f"anchor_id={action}[" in retry and f"source_id={speech if fix_pick else action}[" in retry
    assert f"候选 {speech}[" in retry and "narration" in retry and history["anchor_id"] in retry
    assert records[1]["plan_in"] == before and len(svc.requests) == 3


def test_same_words_do_not_transfer_quote_identity(records):
    novel, first, _ = _case()
    line = "只有复核完成后才能放行。"
    novel += "旁人重复：“" + line + "”"
    other = _ids(novel)[line]
    original = first["voice_picks"][1]["source_id"]
    assert other != original
    first["facts"][0]["source_ids"].append(other)
    first["voice_picks"][1]["source_id"] = other
    result, _ = _run(novel, first, first)
    assert not result["executable"]
    error = records[0]["problems_out"][0]
    assert error["code"] == "voice_missing_anchor"
    assert f"候选 {original}[" in error["reason"] and other not in error["reason"].split("候选 ")[1]


def test_unsplittable_sources_retry_with_menu_and_preserved_evidence(records):
    novel, first, second = _case()
    bad = copy.deepcopy(first)
    fact = bad["facts"][0]
    action = fact["requirements"][0]
    action["delivery"] = "narration"
    ref = action["anchor_id"]
    bad["voice_picks"].append(dict(requirement_id=action["id"], source_id=ref))
    result, svc = _run(novel, bad, first, second, semantic_reviewer=lambda packet: [])
    assert result["executable"] and len(svc.requests) == 3
    assert records[0]["problems_out"][0]["code"] == "voice_unrepresentable"
    feedback = svc.requests[1].user_prompt.split("[voice_unrepresentable]")[-1]
    assert f"source_id={ref}" in feedback and "合法句末" in feedback and "15s" in feedback
    assert f"{ref}.1" in feedback and "需重审锚点" in feedback
    assert records[1]["plan_in"] == bad
    assert first["facts"][0]["source_ids"] == fact["source_ids"]


def test_budget_diagnostics_include_actual_total_and_picks():
    novel, first, _ = _case()
    menu = lpt._source_menu(novel, 15)[1]
    locked = route.prepare(first, novel, menu, 15, 100).lock
    with pytest.raises(route.PickErrors) as caught:
        route.prepare(first, novel, menu, 15, 1)
    code, path, reason = caught.value.issues[0]
    assert code == "BUDGET_INFEASIBLE" and "source_id=@" in path
    assert f"{locked.total_sec:.2f}s / 预算 1s" in reason and "不可拆段" not in reason


@pytest.mark.parametrize(("hooks", "expected", "uids"), [
    (["V3"], "B4/台词2", ["d02"]),
    (["V1", "V3"], "B2/台词1；B4/台词2", ["d01", "d02"]),
])
def test_hook_identity_survives_equal_dialogue_and_roundtrip(records, hooks, expected, uids):
    from shared import presentation_contract as pc

    novel, first, second = _case()
    quote = "只有复核完成后才能放行。"
    novel += "值班员重复：“" + quote + "”"
    other = _ids(novel)[quote]
    assert other != first["voice_picks"][1]["source_id"]
    first["facts"].append(dict(
        id="F2", event_id="E1", claim="值班员重复放行条件。", source_ids=[other], requirements=[
            dict(id="D", statement="值班员重复放行条件。", anchor_id=other, delivery="spoken", speaker="值班员")
        ]))
    first["voice_picks"].append(dict(requirement_id="D", source_id=other))
    second["shot_beats"].append(dict(event_id="E1", text="值班员朝门外重复放行条件。", purpose="重申",
                                     source_id=other, voice_id="V3", visual_ids=[], fatal_victims=[]))
    second["hook_voice_ids"] = hooks
    result, svc = _run(novel, first, second, second)
    assert result["executable"] and len(svc.requests) == 2, result.get("failure")
    plan = result["plan"]
    assert plan["hook_carrier"] == expected and plan["hook_spoken"] == [quote] * len(hooks)
    view, problems = pc.view_from_plan(plan)
    assert not problems and view["hook_bindings"]["spoken_uids"] == uids
    assert pc.plan_from_view(view)["hook_spoken"] == [quote] * len(hooks)
    assert production.admit_production_plan(plan, novel)["admitted"]
    for changed in (dict(plan, hook_carrier="B2/台词1"), dict(plan, hook_spoken=[])):
        with pytest.raises(ValueError):
            production.admit_production_plan(changed, novel)


def test_equal_dialogue_does_not_enable_occurrence_shortcut_on_legacy_plan():
    from shared import presentation_contract as pc

    lines = ["同一句。", "同一句。"]
    plan = dict(hook_spoken=lines[:1])
    assert pc.declared_hook_indices(plan, lines, [2]) is None
    assert pc.declared_hook_indices(dict(plan, evidence_locked=True, voice_contract=None), lines, [2]) is None


def test_pick_outside_fact_reported_alongside_missing_pick(records):
    novel, first, _ = _case()
    fact = first["facts"][0]
    whole = fact["source_ids"][0]
    part = whole + ".1"
    fact["source_ids"][0] = part
    fact["requirements"][0].update(delivery="narration", anchor_id=part)
    first["voice_picks"].pop(0)
    first["voice_picks"].append(dict(requirement_id="A", source_id=whole))
    result, svc = _run(novel, first, first)
    assert not result["executable"]
    issues = records[0]["problems_out"]
    assert [p["code"] for p in issues][:2] == ["voice_outside_fact", "voice_requirement_missing"]
    assert "voice_unrepresentable" in [p["code"] for p in issues][2:]
    retry = svc.requests[1].user_prompt
    assert "requirement_id=A" in retry and f"anchor_id={part}[" in retry and "C  narration" in retry


def test_reject_invented_dialogue_and_retry_before_lock(records):
    novel, first, second = _case()
    bad = copy.deepcopy(first)
    bad["facts"][0]["requirements"][2].update(delivery="spoken", speaker="值班员")
    result, service = _run(novel, bad, first, second, semantic_reviewer=lambda packet: [])
    assert result["executable"], result["failure"]
    assert records[0]["problems_out"][0]["code"] == "voice_quote_missing"
    assert records[1]["plan_in"] == bad and records[2]["plan_in"]["source_plan"] == first
    assert len(service.requests) == 3


def test_inner_monologue_keeps_authoring_role(records):
    novel, first, second = _case()
    thought = "此前从未有船获准通行。"
    novel = novel.replace(thought, "“" + thought + "”")
    q = first["facts"][0]["requirements"][-1]
    q.update(delivery="inner_monologue", speaker="值班员")
    result, _ = _run(novel, first, second)
    assert result["executable"], result["failure"]
    plan = result["plan"]
    assert plan["narration_lines"][0]["voice_role"] == "值班员"
    assert plan["speech"]["voices"]["N1"]["voice_delivery"] == "inner_monologue"
    assert plan["voice_units"][-1]["speaker"] == "值班员"
    plan["narration_lines"][0]["voice_role"] = "narrator"
    with pytest.raises(ValueError):
        production.admit_production_plan(plan, novel)


@pytest.mark.parametrize("count, expected", [(98, "f99"), (99, "f99_local")])
def test_empty_slice_anchor_avoids_parent_uid_without_bypassing_dialogue(records, count, expected):
    from shared import presentation_contract as pc
    from step01_script_gen import episode_split

    novel, first, second = _case()
    tail = "值班员扣紧窗锁。"
    novel += tail
    first["events"].append(dict(id="E2", summary=tail, kind="收束"))
    second["shot_beats"].append(dict(event_id="E2", source_id=_ids(novel)[tail], voice_id="", text=tail,
                                     purpose="收束", visual_ids=[], fatal_victims=[]))
    # Exercise the UID boundary with shared coverage, without adding repeated speech.
    items = first["facts"][0]["requirements"]
    for i in range(count - len(items)):
        q = dict(items[1], id=f"D{i}")
        items.append(q)
        first["voice_picks"].append(dict(requirement_id=q["id"], source_id=q["anchor_id"]))
    result, _ = _run(novel, first, second)
    assert result["executable"], result.get("failure")
    base = result["plan"]
    parent, errors = pc.view_from_plan(base)
    assert not errors and len(base["fact_uids"]) == count
    beat = parent["beats"][-1]
    spec = dict(episode_index=2, events=[tail], event_indices=[1], beats=[beat],
                beat_uids=[beat["uid"]], fatal_victims=[])
    child = episode_split.build_episode_subplan(base, spec, novel, episode_count=2)
    assert child["fact_uids"] == [expected] and expected not in base["fact_uids"]
    view, errors = pc.view_from_plan(child)
    assert not errors
    menu = lpt._source_menu(novel, 15)[1]
    route.verify(child, view, novel, menu)
    with pytest.raises(route.VoiceCompileError, match="voice_binding_changed"):
        route.verify(dict(child, fact_uids=[expected + "_local"]), view, novel, menu)
    # Directly slicing an empty event does not make it an admissible standalone episode.
    with pytest.raises(ValueError):
        production.admit_production_plan(child, novel)


def test_three_episodes_dispatch_and_readback(records, tmp_path, monkeypatch):
    from shared import config
    monkeypatch.setenv("EPISODE_SPLIT_ENABLED", "1")
    monkeypatch.setattr(config, "DURATION_MAX_SEC", 170)
    novel, first, second = _multi()
    second["hook_voice_ids"] = ["V3"]
    result, _ = _run(novel, first, second, budget_max=680)
    assert result["executable"], result["failure"]
    base = result["plan"]
    identity = dict(book_index=1, book_name="测试卷", chapter_index=1)
    out = {}

    def capture(path, schedule, plans, source, budget, *_args, prior_actors=None):
        out.update(schedule=schedule, plans=plans)
        from step01_v2.chapter_capacity import ensure_capacity_review
        proof = episodes.ensure_identity_review(path, schedule, source, budget, prior_actors=prior_actors)
        ensure_capacity_review(path, schedule, source, budget, proof)
        return {"status": "offline"}

    monkeypatch.setattr(episodes, "dispatch", capture)
    from types import SimpleNamespace
    import _text_gen
    from step01_v2.actor_identity import load_identity_proof
    reviewed = []
    def identity_generate(req):
        reviewed.append(req)
        identity = req.json_schema["name"] == "director_actor_identity_review"
        return SimpleNamespace(success=True, truncated=False,
                               call_id="offline_identity_review" if identity else "offline_capacity_review",
                               text='{"groups":[]}' if identity else '{"version":2,"vehicles":[]}')
    monkeypatch.setattr(_text_gen, "create_service", lambda: SimpleNamespace(generate=identity_generate))
    production.run_v2_chapter_pipeline(identity=identity, novel_text=novel, chapter_dir=tmp_path / "chapter_001",
                                       plan=base, expected_plan_sha256=plan_digest(base), max_total_calls=2)
    plans = out["plans"]
    schedule = out["schedule"]
    assert [req.json_schema["name"] for req in reviewed] == [
        "director_actor_identity_review", "director_chapter_capacity_region_review"]
    assert load_identity_proof(tmp_path / "chapter_001", base, novel)["review_call_id"] == "offline_identity_review"
    for child in plans:
        assert load_identity_proof(tmp_path / "chapter_001", child, novel)["groups"] == []
    assert len(plans) == 3 and schedule["v2"]["plan_sha256"] == plan_digest(base)
    assert [p["hook_carrier"] for p in plans] == ["", "", "B28/台词1"]
    assert plans[2]["hook_spoken"] == [base["dialogue_lines"][2]]
    assert plans[0]["episode_context"]["deferred_fatal_victims"] == ["丁"]
    assert [x["voice_units"][0]["locked_unit_uid"] for x in plans] == [
        u["locked_unit_uid"] for u in base["voice_units"]]
    for spec, plan in zip(schedule["episodes"], plans, strict=True):
        assert plan["voice_contract"] == base["voice_contract"]
        assert production.admit_production_plan(plan, novel, expected_plan_sha256=spec["plan_sha256"])["admitted"]
    from shared import paths
    from step01_script_gen import episode_split
    directory = tmp_path / "chapter_001"
    episode_split.write_episode_plan(directory / paths.EPISODE_PLAN_FILENAME, schedule)
    ep = directory / "ep_01"
    sha, prior = schedule["novel_sha256"], schedule["v2"]["prior_handoff_revision"]
    episodes.verify_child(ep, plans[0], identity, sha, prior)
    with pytest.raises(ValueError):
        episodes.verify_child(ep, plans[0], identity, sha, "changed")
    with pytest.raises(ValueError):
        episodes.verify_child(ep, plans[0], {**identity, "chapter_index": 2}, sha, prior)
    for changed in (dict(base, fatal_beat_refs={"丁": "b01"}), dict(plans[0], fatal_victims=["丁"])):
        with pytest.raises(ValueError):
            production.admit_production_plan(changed, novel)
    broken = copy.deepcopy(plans)
    broken[1]["voice_contract"]["stage1"]["facts"].clear()
    with pytest.raises(ValueError, match="voice contract"):
        episodes.verify_partition(base, schedule, broken)


def test_source_menu_labels_source_only_and_prompt_bounds():
    unsplittable = (
        "巡查人员沿着北侧长廊逐一检查所有停靠船只的登记证明和过去三个月内签发的安全检验记录，"
        "值班人员在出口处逐一核验所有准备离开的旅客的身份证件和临时签发的出入码头的通行证明。"
    )
    part_a = "巡查人员沿着北侧长廊逐一检查所有停靠船只的登记证明和过去三个月内签发的安全检验记录；"
    part_b = "值班人员在出口处逐一核验所有准备离开的旅客的身份证件和临时签发的出入码头的通行证明。"
    short = "门外只有一艘船。"
    novel = unsplittable + part_a + part_b + short
    menu, choices = lpt._source_menu(novel, 15)
    by_text = {novel[i:j]: k for k, (i, j) in choices.items()}
    assert f"{by_text[unsplittable]} 仅来源 " in menu
    assert part_a in by_text and part_b in by_text
    assert f"{by_text[part_a]} 仅来源" not in menu and f"{by_text[part_b]} 仅来源" not in menu
    assert f"{by_text[short]} " in menu and f"{by_text[short]} 仅来源" not in menu
    assert " 长 " not in menu and " 可拆 " not in menu
    assert len(route.FACT_PROMPT) <= 1800 and len(route.BEAT_PROMPT) <= 2200
    assert "仅来源" in route.FACT_PROMPT and "可拆" not in route.FACT_PROMPT


def test_wp1_beat_context_lists_legal_ids_and_three_layer_sources():
    novel, first, _ = _case()
    _, menu = lpt._source_menu(novel, 15)
    prepared = route.prepare(first, novel, menu, 15, 680)
    ctx = route.beat_context(prepared, novel)
    assert "合法 visual_ids（" in ctx
    assert "\nA / E1 " in ctx
    assert "合法 hook_voice_ids（" in ctx
    assert "\nV1 / E1 / 值班员 " in ctx
    assert "完整事实来源与义务对照" in ctx
    assert "固定声音单元" in ctx
    mapped = route.beat_context(prepared, novel, menu=menu)
    assert "各事件至少独立有声拍数" in mapped
    for unit in prepared.lock.units:
        refs = route._covering_menu_refs(unit.span, menu)
        assert f"精确来源[{unit.span.start},{unit.span.end})" in mapped
        if refs:
            assert f"首选={refs[0]}" in mapped
    # Coordinates do not change the lock or silently manufacture evidence.
    assert route.beat_context(prepared, novel) == ctx


def test_wp1_same_beat_voice_req_normalized_and_cross_beat_rejected(records):
    novel, first, second = _case()
    redundant = copy.deepcopy(second)
    # Beat 1 mounts V1 (which carries requirement B); putting B in visual_ids on the SAME beat is normalized.
    redundant["shot_beats"][1]["visual_ids"] = ["B"]
    result, _ = _run(novel, first, redundant)
    assert result["executable"], result["failure"]
    norms = result["revision"].get("normalizations") or []
    assert any(n["action"] == "dropped_same_beat_voice_req" and n["requirement_id"] == "B" for n in norms)
    # Normalizations MUST also be persisted into round archive and plan.lightweight_plan observability metadata.
    assert any(
        n["action"] == "dropped_same_beat_voice_req" and n["requirement_id"] == "B"
        for n in (records[-1].get("normalizations") or [])
    )
    assert any(
        n["action"] == "dropped_same_beat_voice_req" and n["requirement_id"] == "B"
        for n in (result["plan"]["lightweight_plan"].get("normalizations") or [])
    )

    # Cross-beat voice req in visual_ids MUST be rejected with actionable diagnostics.
    cross_beat = copy.deepcopy(second)
    cross_beat["shot_beats"][0]["visual_ids"] = ["A", "B"]
    _, menu = lpt._source_menu(novel, 15)
    prepared = route.prepare(first, novel, menu, 15, 680)
    with pytest.raises(route.PickErrors) as exc_info:
        route.bind(cross_beat, prepared, menu, novel)
    codes = {c for c, _, _ in exc_info.value.issues}
    assert "visual_binding_invalid" in codes
    msg = str(exc_info.value)
    assert "'B'" in msg and "spoken" in msg and "合法 visual_ids：A" in msg


def test_wp1_hook_inner_monologue_rejected_and_multi_error_collected(records):
    action = "林掌柜推开后院木门。"
    speech = "今晚封巷。"
    thought = "账本绝不能落到外人手里。"
    novel = action + "林掌柜道：“" + speech + "”林掌柜暗想：“" + thought + "”"
    ids = _ids(novel)
    first = dict(
        characters=["林掌柜"],
        events=[dict(id="E1", summary="林掌柜封巷并暗自盘算。", kind="推进")],
        fatal_victims=[],
        facts=[dict(
            id="F1", event_id="E1", claim="林掌柜推门封巷并暗算账本。",
            source_ids=[ids[action], ids[speech], ids[thought]],
            requirements=[
                dict(id="R1", statement="林掌柜推门。", anchor_id=ids[action], delivery="visual", speaker=""),
                dict(id="R2", statement="林掌柜下令封巷。", anchor_id=ids[speech], delivery="spoken", speaker="林掌柜"),
                dict(id="R3", statement="林掌柜暗算账本。", anchor_id=ids[thought], delivery="inner_monologue", speaker="林掌柜"),
            ],
        )],
        voice_picks=[
            dict(requirement_id="R2", source_id=ids[speech]),
            dict(requirement_id="R3", source_id=ids[thought]),
        ],
    )
    bad_second = dict(
        unsupported_fact_ids=[],
        shot_beats=[
            dict(event_id="E1", text="林掌柜推开木门。", purpose="入场", source_id=ids[action],
                 voice_id="", visual_ids=["R1", "R2"], fatal_victims=[]),
            dict(event_id="E1", text="林掌柜下令。", purpose="下令", source_id=ids[speech],
                 voice_id="V1", visual_ids=[], fatal_victims=[]),
            dict(event_id="E1", text="林掌柜低头沉思。", purpose="盘算", source_id=ids[thought],
                 voice_id="V2", visual_ids=[], fatal_victims=[]),
        ],
        end_hook="账本究竟藏在何处？",
        hook_voice_ids=["V2"],  # V2 is inner_monologue, NOT spoken
    )
    _, menu = lpt._source_menu(novel, 15)
    prepared = route.prepare(first, novel, menu, 15, 680)
    with pytest.raises(route.PickErrors) as exc_info:
        route.bind(bad_second, prepared, menu, novel)
    codes = {c for c, _, _ in exc_info.value.issues}
    # Both independent errors collected in one pass; inner_monologue hook is NEVER auto-deleted or converted.
    assert "visual_binding_invalid" in codes
    assert "stage2_hook_spoken_unmatched" in codes
    msg = str(exc_info.value)
    assert "inner_monologue" in msg and "V1" in msg


def test_wp1_shape_before_unsupported_and_owner_routing(records):
    novel, first, second = _case()
    # 1) Invalid unsupported_fact_ids -> owner=stage2, retries Stage 2.
    bad_unsup = copy.deepcopy(second)
    bad_unsup["unsupported_fact_ids"] = ["NON_EXISTENT_FACT"]
    result, svc = _run(novel, first, bad_unsup, second)
    assert result["executable"], result["failure"]
    assert len(svc.requests) == 3

    # 2) Valid locked fact in unsupported_fact_ids -> owner=stage1, stops Stage 2 immediately (no 2nd Stage 2 call).
    valid_unsup = copy.deepcopy(second)
    valid_unsup["unsupported_fact_ids"] = ["F"]
    result2, svc2 = _run(novel, first, valid_unsup, second)
    assert not result2["executable"]
    assert len(svc2.requests) == 2
    assert any(p.get("code") == "voice_contract_unsupported" and p.get("owner") == "stage1"
               for p in result2["acceptance"]["problems"])

    # 3) Malformed schema with unsupported_fact_ids -> _shape catches schema error BEFORE unsupported_fact_ids.
    malformed = copy.deepcopy(valid_unsup)
    del malformed["end_hook"]
    _, menu = lpt._source_menu(novel, 15)
    prepared = route.prepare(first, novel, menu, 15, 680)
    with pytest.raises(route.VoiceCompileError) as exc_info:
        route.bind(malformed, prepared, menu, novel)
    assert exc_info.value.code == "voice_contract_fields"

    # 4) Structured admission_code routing (not substring matching on reason text),
    # plus real exception-chain reachability from admit_production_plan -> _v2_admission_problems.
    assert lpt._problem_owner(
        {"code": "stage2_v2_admission_failed", "admission_code": "LEGACY_VOICE_AMBIGUOUS", "reason": "x"},
        stage1=False,
    ) == "stage1"
    assert lpt._problem_owner(
        {"code": "stage2_v2_admission_failed", "reason": "voice_contract beat mismatch"},
        stage1=False,
    ) == "stage2"
    tampered_digest = copy.deepcopy(result["plan"])
    tampered_digest["lightweight_plan"]["voice_lock_sha256"] = "0" * 64
    adm_probs = lpt._v2_admission_problems(tampered_digest, novel, None)
    assert adm_probs and adm_probs[0].get("admission_code") == "voice_lock_digest"
    assert lpt._problem_owner(adm_probs[0], stage1=False) == "stage1"


def test_wp2_v2_uid_allows_identical_lines_from_different_speakers_while_legacy_rejects(records):
    from step01_v2 import chapter as v2_chapter

    line = "开门。"
    novel = "陈掌柜敲门喊道：“" + line + "”周捕快在街口喝道：“" + line + "”"
    _, menu = lpt._source_menu(novel, 15)
    matches = [ref for ref, (i, j) in menu.items() if novel[i:j] == line]
    assert len(matches) == 2
    ref1, ref2 = matches
    first = dict(
        characters=["陈掌柜", "周捕快"],
        events=[dict(id="E1", summary="两人先后喊开门。", kind="推进")],
        fatal_victims=[],
        facts=[dict(
            id="F1", event_id="E1", claim="陈掌柜与周捕快先后喊开门。",
            source_ids=[ref1, ref2],
            requirements=[
                dict(id="R1", statement="陈掌柜喊开门。", anchor_id=ref1, delivery="spoken", speaker="陈掌柜"),
                dict(id="R2", statement="周捕快喊开门。", anchor_id=ref2, delivery="spoken", speaker="周捕快"),
            ],
        )],
        voice_picks=[
            dict(requirement_id="R1", source_id=ref1),
            dict(requirement_id="R2", source_id=ref2),
        ],
    )
    second = dict(
        unsupported_fact_ids=[],
        shot_beats=[
            dict(event_id="E1", text="陈掌柜敲门。", purpose="第一次喊门", source_id=ref1,
                 voice_id="V1", visual_ids=[], fatal_victims=[]),
            dict(event_id="E1", text="周捕快在街口喝问。", purpose="第二次喊门", source_id=ref2,
                 voice_id="V2", visual_ids=[], fatal_victims=[]),
        ],
        end_hook="门后无人应答。",
        hook_voice_ids=[],
    )
    result, _ = _run(novel, first, second)
    assert result["executable"], result["failure"]
    plan = result["plan"]
    source = {"plan_sha256": plan_digest(plan)}
    voices = v2_chapter._locked_voices(source, plan)
    assert voices["D1"]["speaker_name"] == "陈掌柜"
    assert voices["D2"]["speaker_name"] == "周捕快"

    # Same unit_uid with conflicting speakers MUST trigger INVALID_SPEECH_PLAN (proves guard is live).
    conflicting = copy.deepcopy(plan)
    dup_unit = copy.deepcopy(conflicting["voice_units"][0])
    dup_unit["speaker"] = "周捕快"
    conflicting["voice_units"].append(dup_unit)
    conflict_source = {"plan_sha256": plan_digest(conflicting)}
    with pytest.raises(v2_chapter.SpatialIrError) as conflict_exc:
        v2_chapter._locked_voices(conflict_source, conflicting)
    assert conflict_exc.value.code == "INVALID_SPEECH_PLAN"

    # Legacy (non-v2) plan MUST still reject identical lines from different speakers.
    legacy = copy.deepcopy(plan)
    legacy.pop("voice_contract", None)
    if isinstance(legacy.get("lightweight_plan"), dict):
        legacy["lightweight_plan"]["route"] = "legacy"
    legacy_source = {"plan_sha256": plan_digest(legacy)}
    with pytest.raises(v2_chapter.SpatialIrError) as exc_info:
        v2_chapter._locked_voices(legacy_source, legacy)
    assert exc_info.value.code == "LEGACY_VOICE_AMBIGUOUS"


def test_wp3_semantic_reviewer_blocks_all_four_semantic_classes(records):
    novel, first, second = _case()
    seen_packets = []

    def reviewer(packet):
        seen_packets.append(packet)
        if len(seen_packets) == 1:
            return [
                {
                    "dimension": "requirement_to_carrier",
                    "code": "speaker_attribution_error",
                    "requirement_id": "B",
                    "fact_id": "F",
                    "source_excerpt": "只有复核完成后才能放行。",
                    "reason": "说话人误归给名册内另一角色，需按原文核对归属",
                    "suggestion": "改为实际发声者值班员",
                },
                {
                    "dimension": "requirement_to_carrier",
                    "code": "negation_polarity_error",
                    "requirement_id": "C",
                    "fact_id": "F",
                    "source_excerpt": "此前从未有船获准通行。",
                    "reason": "否定极性翻转，漏掉从未二字",
                    "suggestion": "保留此前从未获准通行的否定结论",
                },
                {
                    "dimension": "requirement_to_carrier",
                    "code": "delivery_mode_mismatch",
                    "requirement_id": "B",
                    "fact_id": "F",
                    "source_excerpt": "只有复核完成后才能放行。",
                    "reason": "出口对白误标为内心独白",
                    "suggestion": "改为 spoken",
                },
                {
                    "dimension": "requirement_to_carrier",
                    "code": "anchor_omits_key_conclusion",
                    "requirement_id": "C",
                    "fact_id": "F",
                    "source_excerpt": "此前从未有船获准通行。",
                    "reason": "锚点遗漏关键结论，需补全来源句",
                    "suggestion": "改选含完整结论的原文编号",
                },
            ]
        return []

    result, svc = _run(novel, first, first, second, semantic_reviewer=reviewer)
    assert result["executable"], result["failure"]
    assert len(seen_packets) == 2
    assert len(svc.requests) == 3
    retry_prompt = svc.requests[1].user_prompt
    for code in (
        "speaker_attribution_error",
        "negation_polarity_error",
        "delivery_mode_mismatch",
        "anchor_omits_key_conclusion",
    ):
        assert code in retry_prompt


def test_wp3_llm_semantic_review_closed_loop_fail_closed_and_archive_rounds(records, monkeypatch):
    novel, first, second = _case()
    _, menu = lpt._source_menu(novel, 15)
    prepared = route.prepare(first, novel, menu, 15, 680)

    # Fail-closed: non-dict item inside findings or non-list findings MUST NOT return [].
    bad_item_issues = route.validate_semantic_findings(["speaker is wrong"], prepared)
    assert bad_item_issues and bad_item_issues[0][0] == "semantic_review_protocol_error"
    bad_type_issues = route.validate_semantic_findings("not_a_list", prepared)
    assert bad_type_issues and bad_type_issues[0][0] == "semantic_review_protocol_error"

    # Unified env-driven activation across prepare_frozen_plan (even with non-None service) + archive round monotonicity.
    monkeypatch.setenv(route.SEMANTIC_REVIEW_ENV, "1")
    reject_review = {
        "findings": [
            {
                "dimension": "requirement_to_carrier",
                "code": "speaker_attribution_error",
                "requirement_id": "B",
                "fact_id": "F",
                "source_excerpt": "只有复核完成后才能放行。",
                "reason": "名册内说话人归属错误",
                "suggestion": "核对原文发声者",
            }
        ]
    }
    pass_review = {"findings": []}
    budget = production.CallBudget(max_total_calls=5)
    svc = _Svc([first, reject_review, first, pass_review, second])
    bundle = production.prepare_frozen_plan(novel, service=svc, budget=budget)
    assert bundle["admitted"]
    assert budget.total_model_calls == len(svc.requests) == 5
    assert svc.schemas == [
        route.FACT_SCHEMA["name"],
        route.SEMANTIC_REVIEW_SCHEMA["name"],
        route.FACT_SCHEMA["name"],
        route.SEMANTIC_REVIEW_SCHEMA["name"],
        route.BEAT_SCHEMA["name"],
    ]
    assert "speaker_attribution_error" in svc.requests[2].user_prompt
    assert [(r["round"], r["stage"], r["kind"]) for r in records] == [
        (1, "stage1_lock", "ok"),
        (2, "stage1_semantic_review", "illegal"),
        (3, "stage1_lock", "ok"),
        (4, "stage1_semantic_review", "ok"),
        (5, "stage2_fill", "ok"),
    ]


def test_wp3_fatal_beat_premature_rejected_and_grounded_flashback_allowed():
    fv_schema = route.FACT_SCHEMA["schema"]["properties"]["fatal_victims"]["items"]
    assert {"name", "event_id", "evidence_id", "flashback_evidence_id"} == set(fv_schema["required"])
    assert "evidence_id" in route.FACT_PROMPT and "flashback_evidence_id" in route.FACT_PROMPT
    assert len(route.FACT_PROMPT) <= 1800

    intro = "船夫把缆绳系在石柱上。"
    speech = "风浪马上就来。"
    death = "巨浪掀翻渡船，船夫当场沉没丧命。"
    flash = "岸上众人早已记起船夫葬身鱼腹的旧事。"
    novel = intro + "船夫喊道：“" + speech + "”" + death + flash
    ids = _ids(novel)
    first = dict(
        characters=["船夫"],
        events=[dict(id="E1", summary="船夫系缆后遇巨浪丧命。", kind="推进")],
        fatal_victims=[dict(name="船夫", event_id="E1", evidence_id=ids[death], flashback_evidence_id="")],
        facts=[dict(
            id="F1", event_id="E1", claim="船夫喊风浪后被巨浪掀翻丧命。",
            source_ids=[ids[intro], ids[speech], ids[death]],
            requirements=[
                dict(id="R1", statement="船夫系缆。", anchor_id=ids[intro], delivery="visual", speaker=""),
                dict(id="R2", statement="船夫警告风浪。", anchor_id=ids[speech], delivery="spoken", speaker="船夫"),
                dict(id="R3", statement="船夫沉没丧命。", anchor_id=ids[death], delivery="visual", speaker=""),
            ],
        )],
        voice_picks=[dict(requirement_id="R2", source_id=ids[speech])],
    )
    _, menu = lpt._source_menu(novel, 15)
    prepared = route.prepare(first, novel, menu, 15, 680)

    premature = dict(
        unsupported_fact_ids=[],
        shot_beats=[
            dict(event_id="E1", text="船夫系缆绳。", purpose="开场", source_id=ids[intro],
                 voice_id="", visual_ids=["R1"], fatal_victims=["船夫"]),
            dict(event_id="E1", text="船夫警告风浪。", purpose="警告", source_id=ids[speech],
                 voice_id="V1", visual_ids=[], fatal_victims=[]),
            dict(event_id="E1", text="巨浪掀翻渡船。", purpose="遇难", source_id=ids[death],
                 voice_id="", visual_ids=["R3"], fatal_victims=[]),
        ],
        end_hook="渡口只剩断缆。",
        hook_voice_ids=[],
    )
    with pytest.raises(route.PickErrors) as exc_info:
        route.bind(premature, prepared, menu, novel)
    assert any(c == "stage2_fatal_beat_premature" for c, _, _ in exc_info.value.issues)

    # Binding on the actual death evidence beat succeeds.
    on_time = copy.deepcopy(premature)
    on_time["shot_beats"][0]["fatal_victims"] = []
    on_time["shot_beats"][2]["fatal_victims"] = ["船夫"]
    bound = route.bind(on_time, prepared, menu, novel)
    assert bound["beat_fatal_victims"] == [dict(name="船夫", beat_index=3)]

    # Grounded flashback evidence allows earlier beat when flashback_evidence_id is explicitly declared.
    first_fb = copy.deepcopy(first)
    first_fb["fatal_victims"] = [dict(name="船夫", event_id="E1", evidence_id=ids[death], flashback_evidence_id=ids[intro])]
    prepared_fb = route.prepare(first_fb, novel, menu, 15, 680)
    bound_fb = route.bind(premature, prepared_fb, menu, novel)
    assert bound_fb["beat_fatal_victims"] == [dict(name="船夫", beat_index=1)]

    # P07 fail-closed: empty evidence_id="" and omitted evidence_id MUST both be rejected in prepare().
    first_empty_ev = copy.deepcopy(first)
    first_empty_ev["fatal_victims"] = [dict(name="船夫", event_id="E1", evidence_id="", flashback_evidence_id="")]
    with pytest.raises(route.PickErrors) as empty_exc:
        route.prepare(first_empty_ev, novel, menu, 15, 680)
    assert any(c == "death_evidence_missing" for c, _, _ in empty_exc.value.issues)

    first_omitted_ev = copy.deepcopy(first)
    first_omitted_ev["fatal_victims"] = [dict(name="船夫", event_id="E1")]
    with pytest.raises(route.PickErrors) as omit_exc:
        route.prepare(first_omitted_ev, novel, menu, 15, 680)
    assert any(c == "death_evidence_missing" for c, _, _ in omit_exc.value.issues)


def test_wp4_director_prompt_exact_hook_binding_and_all_three_entries(records):
    line = "开门。"
    narr = "院外回荡着开门二字。"
    novel = narr + "陈掌柜敲门喊道：“" + line + "”周捕快在街口喝道：“" + line + "”"
    _, menu = lpt._source_menu(novel, 15)
    narr_ref = next(ref for ref, (i, j) in menu.items() if novel[i:j] == narr)
    line_refs = [ref for ref, (i, j) in menu.items() if novel[i:j] == line]
    assert len(line_refs) == 2
    ref1, ref2 = line_refs
    first = dict(
        characters=["陈掌柜", "周捕快"],
        events=[dict(id="E1", summary="两人先后喊开门。", kind="推进")],
        fatal_victims=[],
        facts=[dict(
            id="F1", event_id="E1", claim="院外回荡开门声，陈掌柜与周捕快先后喊开门。",
            source_ids=[narr_ref, ref1, ref2],
            requirements=[
                dict(id="R0", statement="院外回荡着开门二字。", anchor_id=narr_ref, delivery="narration", speaker=""),
                dict(id="R1", statement="陈掌柜喊开门。", anchor_id=ref1, delivery="spoken", speaker="陈掌柜"),
                dict(id="R2", statement="周捕快喊开门。", anchor_id=ref2, delivery="spoken", speaker="周捕快"),
            ],
        )],
        voice_picks=[
            dict(requirement_id="R0", source_id=narr_ref),
            dict(requirement_id="R1", source_id=ref1),
            dict(requirement_id="R2", source_id=ref2),
        ],
    )
    second = dict(
        unsupported_fact_ids=[],
        shot_beats=[
            dict(event_id="E1", text="雨夜院门紧闭。", purpose="铺垫", source_id=narr_ref,
                 voice_id="V1", visual_ids=[], fatal_victims=[]),
            dict(event_id="E1", text="陈掌柜敲门。", purpose="第一次喊门", source_id=ref1,
                 voice_id="V2", visual_ids=[], fatal_victims=[]),
            dict(event_id="E1", text="周捕快在街口喝问。", purpose="收束", source_id=ref2,
                 voice_id="V3", visual_ids=[], fatal_victims=[]),
        ],
        end_hook="门后传来落锁声。",
        hook_voice_ids=["V3"],  # ONLY D2 (周捕快), must NOT pull in N1 or D1 (陈掌柜)!
    )
    result, _ = _run(novel, first, second)
    assert result["executable"], result["failure"]
    plan = result["plan"]
    bundle = production.admit_production_plan(plan, novel)
    identity = {"book_index": 1, "book_name": "测试卷", "chapter_index": 1}

    prompt = production.build_author_user_prompt(
        identity=identity, novel_text=novel, plan_bundle=bundle,
    )
    payload_str = prompt[prompt.index("{"):prompt.index("\n\n# 本章小说原文")]
    payload = json.loads(payload_str)
    hook_obj = payload["chapter_hook"]
    assert hook_obj["end_hook"] == "门后传来落锁声。"
    assert hook_obj["hook_voice_refs"] == [
        {"id": "D2", "beats": [3], "speaker_name": "周捕快", "text": "开门。"}
    ]

    # Verify all 3 director entry points actually send chapter_hook in their outgoing user_prompt.
    capture_svc = _Svc([{"shots": []}, {"shots": []}, {"shots": []}])
    adapter = production.OpenCodeTextAdapter(service=capture_svc)
    adapter.author_ir(identity=identity, novel_text=novel, plan_bundle=bundle)
    adapter.author_skeleton(identity=identity, novel_text=novel, plan_bundle=bundle)
    adapter.author_details(identity=identity, novel_text=novel, plan_bundle=bundle, skeleton={"shots": []})
    assert len(capture_svc.requests) == 3
    for req in capture_svc.requests:
        assert '"chapter_hook"' in req.user_prompt
        assert "门后传来落锁声。" in req.user_prompt
        assert '"speaker_name": "周捕快"' in req.user_prompt


def test_wp5_verify_catches_beat_text_purpose_events_end_hook_and_verify_child_parity(records, tmp_path, monkeypatch):
    from shared import config, paths
    from step01_script_gen import episode_split

    novel, first, second = _case()
    second["end_hook"] = "码头铁链晃动。"
    result, _ = _run(novel, first, second)
    assert result["executable"], result["failure"]
    base = result["plan"]

    # P09: tampering with beat text, beat purpose, main_events, or end_hook MUST fail verification.
    bad_text = copy.deepcopy(base)
    bad_text["shot_beats"][0] = bad_text["shot_beats"][0].replace("值班员把告示牌固定在木桩上。", "被篡改的节拍画面。")
    with pytest.raises(ValueError):
        production.admit_production_plan(bad_text, novel)

    bad_purpose = copy.deepcopy(base)
    bad_purpose["shot_beats"][0] = bad_purpose["shot_beats"][0].replace("挂牌", "被篡改的目的")
    with pytest.raises(ValueError):
        production.admit_production_plan(bad_purpose, novel)

    bad_events = copy.deepcopy(base)
    bad_events["main_events"][0] = "被篡改的主线事件。"
    with pytest.raises(ValueError):
        production.admit_production_plan(bad_events, novel)

    bad_hook = copy.deepcopy(base)
    bad_hook["end_hook"] = "被篡改的章末钩子。"
    with pytest.raises(ValueError):
        production.admit_production_plan(bad_hook, novel)

    # P10: verify_child AND verify_partition MUST consistently reject tampered parent_beats / voice_contract
    # and non-last-episode end_hook tampering, and handle episode_context=None cleanly.
    monkeypatch.setenv("EPISODE_SPLIT_ENABLED", "1")
    monkeypatch.setattr(config, "DURATION_MAX_SEC", 170)
    m_novel, m_first, m_second = _multi()
    m_res, _ = _run(m_novel, m_first, m_second, budget_max=680)
    assert m_res["executable"], m_res["failure"]
    m_base = m_res["plan"]
    identity = dict(book_index=1, book_name="测试卷", chapter_index=1)
    schedule, plans = episodes.prepare_episodes(m_base, m_novel, identity, "rev0")

    bad_non_last_hook = copy.deepcopy(plans[0])
    bad_non_last_hook["end_hook"] = "被篡改的非末集钩子。"
    with pytest.raises(ValueError):
        production.admit_production_plan(bad_non_last_hook, m_novel)

    directory = tmp_path / "chapter_001"
    ep = directory / "ep_01"
    tampered_child = copy.deepcopy(plans[0])
    tampered_child["episode_context"]["parent_beats"] = list(reversed(tampered_child["episode_context"]["parent_beats"]))
    tampered_schedule = copy.deepcopy(schedule)
    tampered_schedule["episodes"][0]["plan_sha256"] = plan_digest(tampered_child)
    episode_split.write_episode_plan(directory / paths.EPISODE_PLAN_FILENAME, tampered_schedule)
    with pytest.raises(ValueError, match="voice contract"):
        episodes.verify_child(ep, tampered_child, identity, tampered_schedule["novel_sha256"], "rev0")
    with pytest.raises(ValueError, match="voice contract"):
        episodes.verify_partition(m_base, tampered_schedule, [tampered_child, *plans[1:]])

    none_ctx_child = copy.deepcopy(plans[0])
    none_ctx_child["episode_context"] = None
    with pytest.raises(ValueError, match="voice contract"):
        episodes._verify_episode_voice_and_beats(m_base, schedule["episodes"][0], none_ctx_child)


def test_ch01_frozen_three_responses_offline_replay():
    from pathlib import Path
    from shared import chapter_reader, config

    fixture_path = Path(__file__).resolve().parent / "fixtures" / "route_a_v2_ch01_run3149f860.json"
    fx = json.loads(fixture_path.read_text(encoding="utf-8"))
    novel_file = config.resolve_novel_file()
    assert novel_file and Path(novel_file).is_file(), f"Missing Ch01 novel file: {novel_file}"
    novel = chapter_reader.extract_section(str(novel_file), fx["chapter"], analyze_scenes=False)
    cap_sec, budget_sec = 15.0, 680.0
    stage1 = fx["calls"][0]["response"]
    stage2_raw_1 = fx["calls"][1]["response"]
    stage2_raw_2 = fx["calls"][2]["response"]
    _, menu = lpt._source_menu(novel, cap_sec)
    # Historical addcee3b Stage 1 fixture precedes P07 evidence_id; opt into legacy compat explicitly.
    prepared = route.prepare(stage1, novel, menu, cap_sec, budget_sec, allow_legacy_fatal=True)

    # Bucket A: both raw Stage 2 attempts normalize R1/R2 same-beat redundancy,
    # and STILL reject V17 inner_monologue hook without auto-deleting or converting to spoken.
    for raw_s2 in (stage2_raw_1, stage2_raw_2):
        norms_raw: list[dict] = []
        with pytest.raises(route.PickErrors) as exc_info:
            route.bind(raw_s2, prepared, menu, novel, normalizations=norms_raw)
        assert [n["requirement_id"] for n in norms_raw] == ["R1", "R2"]
        codes = {c for c, _, _ in exc_info.value.issues}
        assert codes == {"stage2_hook_spoken_unmatched"}
        assert "inner_monologue" in str(exc_info.value)

    # Bucket B: minimal counterfactual (clearing invalid inner_monologue hook_voice_ids)
    # passes bind -> compile -> admit_production_plan full frozen readback cleanly.
    stage2_cf = copy.deepcopy(stage2_raw_1)
    stage2_cf["hook_voice_ids"] = []
    norms_cf: list[dict] = []
    locked, s1_probs = lpt.validate_stage1_lock(prepared.projected, novel, budget_max=budget_sec, shot_cap=cap_sec)
    assert locked is not None and not s1_probs
    bound = route.bind(stage2_cf, prepared, menu, novel, normalizations=norms_cf)
    assert [n["requirement_id"] for n in norms_cf] == ["R1", "R2"]
    merged, s2_probs = lpt.merge_and_validate_stage2(locked, bound, novel, budget_max=budget_sec, shot_cap=cap_sec)
    assert merged is not None and not s2_probs
    compiled, c_probs = lpt.compile_locked_stage2_plan(
        locked, merged, novel, budget_max=budget_sec,
        voice_context=dict(stage1=stage1, stage2=stage2_cf, prepared=prepared, cap=cap_sec, budget=budget_sec),
    )
    assert compiled is not None and not c_probs
    admitted = production.admit_production_plan(compiled, novel, chapter_budget_sec=budget_sec)
    assert admitted["admitted"] is False
    assert len(admitted["beats"]) == len(stage2_cf["shot_beats"]) == 35
    assert len(admitted["voice_index"]) == 24


def _long_quote_fixture():
    """Anonymous cross-novel fixture with a >15s comma-only closed quote yielding @G.1..@G.4+."""
    clauses = [
        "巡检官核对北侧码头登记簿",
        "查明三号货舱铅封早已松动",
        "又翻阅押运人随身通行文书",
        "发觉原本约定的交接并未备案",
        "且收货商行从未签署担保凭据",
        "因此本批货物须暂扣库房待审",
        "须待明晨复核无误才准予放行",
    ]
    quote_body = "，".join(clauses)
    intro = "巡检官合上账册。"
    novel = intro + "巡检官宣读：“" + quote_body + "”"
    menu_text, choices = lpt._source_menu(novel, 15)
    parent_ref = next(k for k, (s, e) in choices.items() if novel[s:e] == quote_body)
    alts = sorted(
        (k for k in choices if k.startswith(parent_ref + ".")),
        key=lambda k: int(k.split(".", 1)[1]),
    )
    return novel, intro, quote_body, menu_text, choices, parent_ref, alts


def test_t1_overlap_merge_feedback_candidates_sync_guidance_and_round2_convergence(records):
    novel, intro, _quote, _menu_text, choices, parent_ref, alts = _long_quote_fixture()
    assert len(alts) >= 3, f"expected >=3 alternatives in long quote group, got {alts}"
    ref1, ref2, ref3 = alts[0], alts[1], alts[2]
    # Verify ref1 and ref2 overlap and merge > 15s, while ref3 extends beyond ref2's end and is <= 15s.
    s1, e1 = choices[ref1]
    s2, e2 = choices[ref2]
    s3, e3 = choices[ref3]
    assert s2 < e1 and e3 > e2
    assert lpt._estimate_duration(novel[s1:e2]) > 15.01
    assert lpt._estimate_duration(novel[s3:e3]) <= 15.01
    intro_ref = next(k for k, (s, e) in choices.items() if novel[s:e] == intro)

    round1 = dict(
        characters=["巡检官"],
        events=[dict(id="E1", summary="巡检官核对账册并宣读暂扣决定。", kind="推进")],
        fatal_victims=[],
        facts=[dict(
            id="F1", event_id="E1",
            claim="巡检官合上账册，宣读交接未备案且商行从未担保，决定暂扣货物。",
            source_ids=[intro_ref, parent_ref],
            requirements=[
                dict(id="R0", statement="巡检官合上账册。", anchor_id=intro_ref, delivery="visual", speaker=""),
                dict(id="R1", statement="约定交接并未备案。", anchor_id=ref1, delivery="spoken", speaker="巡检官"),
                dict(id="R2", statement="收货商行从未签署担保凭据。", anchor_id=ref2, delivery="spoken", speaker="巡检官"),
            ],
        )],
        voice_picks=[
            dict(requirement_id="R1", source_id=ref1),
            dict(requirement_id="R2", source_id=ref2),
        ],
    )
    round2 = copy.deepcopy(round1)
    round2["facts"][0]["requirements"][1]["anchor_id"] = ref3
    round2["facts"][0]["requirements"][2]["anchor_id"] = ref3
    round2["voice_picks"] = [
        dict(requirement_id="R1", source_id=ref3),
        dict(requirement_id="R2", source_id=ref3),
    ]
    stage2 = dict(
        unsupported_fact_ids=[],
        shot_beats=[
            dict(event_id="E1", text="巡检官合上甲板账册。", purpose="收册",
                 source_id=intro_ref, voice_id="", visual_ids=["R0"], fatal_victims=[]),
            dict(event_id="E1", text="巡检官当众宣读扣押决定。", purpose="宣读",
                 source_id=ref3, voice_id="V1", visual_ids=[], fatal_victims=[]),
        ],
        end_hook="库房铁门缓缓落锁。",
        hook_voice_ids=[],
    )

    result, svc = _run(novel, round1, round2, stage2, semantic_reviewer=lambda packet: [])
    assert result["executable"], result.get("failure")
    assert len(svc.requests) == 3
    assert records[0]["problems_out"][0]["code"] == "voice_unrepresentable"
    retry_feedback = svc.requests[1].user_prompt.split("上一轮未通过项")[-1]
    assert ref1 in retry_feedback and ref2 in retry_feedback
    assert "重叠合并" in retry_feedback
    assert ref3 in retry_feedback
    assert "fact.source_ids" in retry_feedback and "anchor_id" in retry_feedback
    assert f"含父编号 {parent_ref}" in retry_feedback
    assert "…" not in retry_feedback.split("[voice_unrepresentable]", 1)[1]
    assert production.admit_production_plan(result["plan"], novel)["admitted"]


def test_t2_comma_adjacent_merge_feedback_and_same_group_candidates():
    left_clause = "值班记录员仔细核对了东侧仓库近三个月全部出入库单据的签收日期与经手印鉴"
    right_clause = "同时复查了南门岗哨每日换班交接时登记在册的往来车辆牌号与核验人员名单"
    quote_body = left_clause + "，" + right_clause
    novel = "值班记录员汇报：“" + quote_body + "”"
    _, choices = lpt._source_menu(novel, 15)
    parent_ref = next(k for k, (s, e) in choices.items() if novel[s:e] == quote_body)
    ref1 = next(k for k, (s, e) in choices.items() if novel[s:e] == left_clause)
    ref2 = next(k for k, (s, e) in choices.items() if novel[s:e] == right_clause)
    assert choices[ref1][1] <= choices[ref2][0]
    assert lpt._estimate_duration(left_clause) <= 15.01
    assert lpt._estimate_duration(right_clause) <= 15.01
    assert lpt._estimate_duration(quote_body) > 15.01

    stage1 = dict(
        characters=["值班记录员"],
        events=[dict(id="E1", summary="值班记录员汇报核查情况。", kind="推进")],
        fatal_victims=[],
        facts=[dict(
            id="F1", event_id="E1", claim="值班记录员核对入库单据并复查岗哨登记。",
            source_ids=[parent_ref],
            requirements=[
                dict(id="R1", statement="核对仓库出入库单据签收印鉴。", anchor_id=ref1,
                     delivery="spoken", speaker="值班记录员"),
                dict(id="R2", statement="复查南门岗哨车辆与核验名单。", anchor_id=ref2,
                     delivery="spoken", speaker="值班记录员"),
            ],
        )],
        voice_picks=[
            dict(requirement_id="R1", source_id=ref1),
            dict(requirement_id="R2", source_id=ref2),
        ],
    )
    with pytest.raises(route.PickErrors) as exc_info:
        route.prepare(stage1, novel, choices, 15, 680)
    code, _path, reason = exc_info.value.issues[0]
    assert code == "voice_unrepresentable"
    assert ref1 in reason and ref2 in reason
    assert "逗号相邻合并" in reason and "重叠合并" not in reason
    assert "同组可选" in reason and "fact.source_ids" in reason and "anchor_id" in reason


@pytest.mark.parametrize("delivery", ["spoken", "inner_monologue"])
def test_t3_closed_quote_filtering_for_spoken_inner_and_fail_closed_empty_candidates(delivery):
    novel, _intro, _quote, _menu_text, choices, parent_ref, alts = _long_quote_fixture()
    ref1, ref2, ref3 = alts[0], alts[1], alts[2]
    # Inject a synthetic out-of-quote <=15s menu entry in the same group to verify strict closed-quote filtering.
    out_of_quote_key = f"{parent_ref}.99"
    menu_with_outside = dict(choices)
    menu_with_outside[out_of_quote_key] = (0, 8)  # "巡检官合上账册。" outside quotes, <=15s

    stage1 = dict(
        characters=["巡检官"],
        events=[dict(id="E1", summary="巡检官核查暂扣。", kind="推进")],
        fatal_victims=[],
        facts=[dict(
            id="F1", event_id="E1", claim="巡检官核查交接未备案与商行未担保。",
            source_ids=[parent_ref],
            requirements=[
                dict(id="R1", statement="交接未备案。", anchor_id=ref1, delivery=delivery, speaker="巡检官"),
                dict(id="R2", statement="商行未担保。", anchor_id=ref2, delivery=delivery, speaker="巡检官"),
            ],
        )],
        voice_picks=[
            dict(requirement_id="R1", source_id=ref1),
            dict(requirement_id="R2", source_id=ref2),
        ],
    )
    with pytest.raises(route.PickErrors) as exc_info:
        route.prepare(stage1, novel, menu_with_outside, 15, 680)
    code, _path, reason = exc_info.value.issues[0]
    assert code == "voice_unrepresentable"
    assert ref3 in reason
    assert out_of_quote_key not in reason

    # Fail-closed when NO legal <=cap candidate exists inside closed quotes:
    # keep only parent_ref (over cap), picked refs (over tight cap=10s), and out-of-quote key (outside quotes).
    tight_menu = {
        parent_ref: choices[parent_ref],
        ref1: choices[ref1],
        ref2: choices[ref2],
        out_of_quote_key: (0, 8),
    }
    with pytest.raises(route.PickErrors) as empty_exc:
        route.prepare(stage1, novel, tight_menu, 10, 680)
    e_code, _e_path, e_reason = empty_exc.value.issues[0]
    assert e_code == "voice_unrepresentable"
    assert "同组无合法≤10s候选" in e_reason
    assert out_of_quote_key not in e_reason
    assert "保留全部关键义务" in e_reason

    # Contrast: narration classifies the merged anchor union as infeasible and
    # never surfaces an out-of-fact-source ref as an anchor candidate.
    narr_stage1 = copy.deepcopy(stage1)
    for req in narr_stage1["facts"][0]["requirements"]:
        req.update(delivery="narration", speaker="")
    with pytest.raises(route.PickErrors) as narr_exc:
        route.prepare(narr_stage1, novel, menu_with_outside, 15, 680)
    _n_code, _n_path, n_reason = narr_exc.value.issues[0]
    assert "anchor_union_unrepresentable" in n_reason
    assert out_of_quote_key not in n_reason


def test_t4_feedback_truncation_removed_for_voice_route_and_preserved_for_legacy():
    long_diag = (
        "全章声音估时 283.69s / 预算 680s（含不可拆段原长）。"
        "由 @28.1(13.7s) 与 @28.2(14.2s) 重叠合并为 [1393:1460] 15.36s，"
        "无法按合法句末拆成至多4段且每段≤15s。"
        "同组可选 @28.3 14.9s(需同步锚点)、@28.4 14.8s(需同步锚点)、"
        "@28.1 13.7s(需同步锚点)、@28.2 14.2s(需同步锚点)；"
        "多项义务可共用同一合法≤15s编号，并同步更新对应 fact.source_ids（含父编号 @28 或新选编号）与各义务 anchor_id，保留全部关键义务"
    )
    assert len(long_diag) > 260
    probs = [dict(code="voice_unrepresentable", path="R11、R10", reason=long_diag)]

    v2_fb = lpt._feedback_block(probs, stage1=True, draft=None, voice_route=True)
    assert "…" not in v2_fb
    assert "@28.1(13.7s)" in v2_fb and "@28.3 14.9s" in v2_fb and "保留全部关键义务" in v2_fb
    assert "同组多项义务可共用同一合法编号" in v2_fb

    # Legacy voice_route=False retains exact 160-char middle truncation with tail preserved.
    legacy_probs = [dict(code="new_gate", path="other[2]", reason="头" + "长" * 5000 + "尾")]
    legacy_fb = lpt._feedback_block(legacy_probs, stage1=False, draft=None, voice_route=False)
    assert "长" * 161 not in legacy_fb and "…" in legacy_fb and "尾" in legacy_fb

    # Extreme 5000-char string on voice_route=True is still safely bounded at 800 chars.
    extreme_fb = lpt._feedback_block(legacy_probs, stage1=True, draft=None, voice_route=True)
    assert "长" * 801 not in extreme_fb and "…" in extreme_fb and "尾" in extreme_fb


def test_t5_single_requirement_compat_quote_filter_and_pure_budget_distinction():
    novel, _intro, _quote, _menu_text, choices, parent_ref, alts = _long_quote_fixture()
    ref1 = alts[0]
    # 1) Single-requirement spoken voice_unrepresentable preserves 备选/需重审锚点 and filters out-of-quote keys.
    out_key = f"{parent_ref}.99"
    menu_ext = dict(choices)
    menu_ext[out_key] = (0, 8)
    single_spoken = dict(
        characters=["巡检官"],
        events=[dict(id="E1", summary="巡检官宣读长句。", kind="推进")],
        fatal_victims=[],
        facts=[dict(
            id="F1", event_id="E1", claim="巡检官宣读完整决定。",
            source_ids=[parent_ref],
            requirements=[
                dict(id="R1", statement="巡检官宣读完整决定。", anchor_id=parent_ref,
                     delivery="spoken", speaker="巡检官"),
            ],
        )],
        voice_picks=[dict(requirement_id="R1", source_id=parent_ref)],
    )
    with pytest.raises(route.PickErrors) as single_exc:
        route.prepare(single_spoken, novel, menu_ext, 15, 680)
    s_code, _s_path, s_reason = single_exc.value.issues[0]
    assert s_code == "voice_unrepresentable"
    assert "备选 " in s_reason and "需重审锚点" in s_reason and ref1 in s_reason
    assert out_key not in s_reason

    # 2) Repairable current-draft budget overage on a legal multi-requirement
    # shared <=15s unit is voice_budget_over (never deterministic
    # BUDGET_INFEASIBLE) and does NOT report merge overflow.
    shared_ok = dict(
        characters=["巡检官"],
        events=[dict(id="E1", summary="巡检官宣读扣押。", kind="推进")],
        fatal_victims=[],
        facts=[dict(
            id="F1", event_id="E1", claim="巡检官宣读交接未备案与商行未担保。",
            source_ids=[parent_ref],
            requirements=[
                dict(id="R1", statement="交接未备案。", anchor_id=ref1, delivery="spoken", speaker="巡检官"),
                dict(id="R2", statement="商行未担保。", anchor_id=ref1, delivery="spoken", speaker="巡检官"),
            ],
        )],
        voice_picks=[
            dict(requirement_id="R1", source_id=ref1),
            dict(requirement_id="R2", source_id=ref1),
        ],
    )
    with pytest.raises(route.PickErrors) as budget_exc:
        route.prepare(shared_ok, novel, choices, 15, 5)
    b_code, _b_path, b_reason = budget_exc.value.issues[0]
    assert b_code == "voice_budget_over"
    assert "已按合法单元计时" in b_reason
    assert "重叠合并" not in b_reason and "逗号相邻合并" not in b_reason and "不可拆段" not in b_reason


def test_t6_fail_closed_rejections_no_cap_relaxation_and_sync_guards():
    novel, _intro, _quote, _menu_text, choices, parent_ref, alts = _long_quote_fixture()
    ref1, ref2, ref3 = alts[0], alts[1], alts[2]

    def _base(source_ids, a1, a2, p1, p2):
        return dict(
            characters=["巡检官"],
            events=[dict(id="E1", summary="巡检官核查暂扣。", kind="推进")],
            fatal_victims=[],
            facts=[dict(
                id="F1", event_id="E1", claim="巡检官核查交接未备案与商行未担保。",
                source_ids=source_ids,
                requirements=[
                    dict(id="R1", statement="交接未备案。", anchor_id=a1, delivery="spoken", speaker="巡检官"),
                    dict(id="R2", statement="商行未担保。", anchor_id=a2, delivery="spoken", speaker="巡检官"),
                ],
            )],
            voice_picks=[
                dict(requirement_id="R1", source_id=p1),
                dict(requirement_id="R2", source_id=p2),
            ],
        )

    # 1) Overlap merge > 15s at standard cap=15 (and barely over cap, e.g. +0.15s: never relax 15s cap).
    with pytest.raises(route.PickErrors) as exc1_std:
        route.prepare(_base([parent_ref], ref1, ref2, ref1, ref2), novel, choices, 15, 680)
    assert exc1_std.value.issues[0][0] == "voice_unrepresentable"
    barely_over_cap = lpt._estimate_duration(novel[choices[ref1][0]:choices[ref2][1]]) - 0.15
    assert barely_over_cap > 0
    with pytest.raises(route.PickErrors) as exc1:
        route.prepare(_base([parent_ref], ref1, ref2, ref1, ref2), novel, choices, barely_over_cap, 680)
    assert exc1.value.issues[0][0] == "voice_unrepresentable"

    # 2) Comma-adjacent merge > 15s at cap=15 is rejected fail-closed.
    adj_left = "值班记录员仔细核对了东侧仓库近三个月全部出入库单据的签收日期与经手印鉴"
    adj_right = "同时复查了南门岗哨每日换班交接时登记在册的往来车辆牌号与核验人员名单"
    adj_quote = adj_left + "，" + adj_right
    adj_novel = "值班记录员汇报：“" + adj_quote + "”"
    _, adj_choices = lpt._source_menu(adj_novel, 15)
    adj_parent = next(k for k, (s, e) in adj_choices.items() if adj_novel[s:e] == adj_quote)
    adj_r1 = next(k for k, (s, e) in adj_choices.items() if adj_novel[s:e] == adj_left)
    adj_r2 = next(k for k, (s, e) in adj_choices.items() if adj_novel[s:e] == adj_right)
    adj_s1 = dict(
        characters=["值班记录员"],
        events=[dict(id="E1", summary="值班记录员汇报核查情况。", kind="推进")],
        fatal_victims=[],
        facts=[dict(
            id="F1", event_id="E1", claim="值班记录员核对单据并复查岗哨。",
            source_ids=[adj_parent],
            requirements=[
                dict(id="R1", statement="核对入库单据。", anchor_id=adj_r1, delivery="spoken", speaker="值班记录员"),
                dict(id="R2", statement="复查岗哨登记。", anchor_id=adj_r2, delivery="spoken", speaker="值班记录员"),
            ],
        )],
        voice_picks=[
            dict(requirement_id="R1", source_id=adj_r1),
            dict(requirement_id="R2", source_id=adj_r2),
        ],
    )
    with pytest.raises(route.PickErrors) as exc_adj:
        route.prepare(adj_s1, adj_novel, adj_choices, 15, 680)
    assert exc_adj.value.issues[0][0] == "voice_unrepresentable"

    # 3) Directly picking "仅来源" whole segment is rejected (without falsely claiming overlap merge).
    with pytest.raises(route.PickErrors) as exc2:
        route.prepare(_base([parent_ref], ref1, ref2, parent_ref, parent_ref), novel, choices, 15, 680)
    assert exc2.value.issues[0][0] == "voice_unrepresentable"
    assert "重叠合并" not in exc2.value.issues[0][2] and "同组可选" in exc2.value.issues[0][2]

    # 4) Switching voice_picks to ref3 without syncing anchor_id triggers voice_missing_anchor.
    with pytest.raises(route.PickErrors) as exc3:
        route.prepare(_base([parent_ref], ref1, ref2, ref3, ref3), novel, choices, 15, 680)
    assert {c for c, _, _ in exc3.value.issues} == {"voice_missing_anchor"}

    # 5) Syncing anchor_id & voice_picks to ref3 without parent_ref or ref3 in fact.source_ids fails closed.
    with pytest.raises((route.PickErrors, route.VoiceCompileError)) as exc4:
        route.prepare(_base([ref1], ref3, ref3, ref3, ref3), novel, choices, 15, 680)
    if isinstance(exc4.value, route.PickErrors):
        assert "voice_outside_fact" in {c for c, _, _ in exc4.value.issues}
    else:
        assert exc4.value.code == "anchor_outside_fact"

    # 6) Large group (>6 candidates) caps displayed alternatives at 6 with 等共N项 suffix.
    big_menu = dict(choices)
    base_span = choices[ref3]
    for extra_idx in range(10, 18):
        big_menu[f"{parent_ref}.{extra_idx}"] = (base_span[0], base_span[1] - (extra_idx - 9))
    with pytest.raises(route.PickErrors) as exc_many:
        route.prepare(_base([parent_ref], ref1, ref2, ref1, ref2), novel, big_menu, 15, 680)
    many_reason = exc_many.value.issues[0][2]
    assert "等共" in many_reason and "项；" in many_reason


def test_t7_fact_prompt_bounds_positive_rules_and_example_schema():
    assert len(route.FACT_PROMPT) < 1800
    assert len(route.BEAT_PROMPT) <= 2200
    assert "菜单标明可分段并选的无重叠摘录可分别选用" in route.FACT_PROMPT
    assert "重叠或逗号相邻" in route.FACT_PROMPT
    assert "共用同一合法编号" in route.FACT_PROMPT
    assert "仅来源" in route.FACT_PROMPT
    assert "可拆" not in route.FACT_PROMPT
    forbidden_negatives = ("严禁", "禁止", "不得", "不要", "不可", "不能", "勿", "避免", "拒绝", "无需")
    for word in forbidden_negatives:
        assert word not in route.FACT_PROMPT, f"forbidden negative word found in FACT_PROMPT: {word}"
    example = json.loads(route.FACT_PROMPT[route.FACT_PROMPT.index("{"):])
    route._shape(example, route.FACT_SCHEMA["schema"], "example")


def test_t8_source_menu_choices_invariance_on_anonymous_long_quote():
    novel, intro, quote_body, menu_text, choices, parent_ref, alts = _long_quote_fixture()
    assert f"{parent_ref} 仅来源 {quote_body}" in menu_text
    assert alts == [f"{parent_ref}.{i}" for i in range(1, len(alts) + 1)]
    for key, (start, end) in choices.items():
        assert 0 <= start < end <= len(novel)
        excerpt = novel[start:end]
        assert excerpt == excerpt.strip()
        if key in alts:
            sec = float(lpt._estimate_duration(excerpt))
            assert sec <= 15.01
            assert f"  或 {key} {sec:.1f}s {excerpt}" in menu_text
    intro_ref = next(k for k, (s, e) in choices.items() if novel[s:e] == intro)
    assert f"{intro_ref} 仅来源" not in menu_text


def _sem_reject_finding(reason="名册内说话人归属与本镜来源不符", suggestion="按原文核对发声者并保留修订依据"):
    return {
        "dimension": "requirement_to_carrier",
        "code": "speaker_attribution_error",
        "requirement_id": "B",
        "fact_id": "F",
        "source_excerpt": "只有复核完成后才能放行。",
        "reason": reason,
        "suggestion": suggestion,
    }


def _det_invalid_stage1(first):
    bad = copy.deepcopy(first)
    bad["facts"][0]["requirements"][1]["speaker"] = "旁人"
    return bad


def test_r12_sem_reselect_llm_scenario1_reselect_converges(records, monkeypatch):
    monkeypatch.setenv(route.SEMANTIC_REVIEW_ENV, "1")
    novel, first, second = _case()
    bad = _det_invalid_stage1(first)
    reject_review = {"findings": [_sem_reject_finding()]}
    pass_review = {"findings": []}
    svc = _Svc([bad, first, reject_review, first, pass_review, second])
    budget = production.CallBudget(max_total_calls=24)
    bundle = production.prepare_frozen_plan(novel, service=svc, budget=budget)
    assert bundle["admitted"] is True
    assert budget.total_model_calls == len(svc.requests) == 6
    assert svc.schemas == [
        route.FACT_SCHEMA["name"],
        route.FACT_SCHEMA["name"],
        route.SEMANTIC_REVIEW_SCHEMA["name"],
        route.FACT_SCHEMA["name"],
        route.SEMANTIC_REVIEW_SCHEMA["name"],
        route.BEAT_SCHEMA["name"],
    ]
    a3_prompt = svc.requests[3].user_prompt
    assert "speaker_attribution_error" in a3_prompt
    assert "修订依据" in a3_prompt
    assert "按原文核对发声者并保留修订依据" in a3_prompt
    assert [(r["round"], r["stage"], r["stage_attempt"], r["kind"], r["next_action"]) for r in records] == [
        (1, "stage1_lock", 1, "illegal", "retry_stage1"),
        (2, "stage1_lock", 2, "ok", "stage1_semantic_review"),
        (3, "stage1_semantic_review", 2, "illegal", "retry_stage1"),
        (4, "stage1_lock", 3, "ok", "stage1_semantic_review"),
        (5, "stage1_semantic_review", 3, "ok", "stage2_fill"),
        (6, "stage2_fill", 1, "ok", "accept"),
    ]


def test_r12_sem_reselect_callable_scenario1_reselect_converges(records):
    novel, first, second = _case()
    bad = _det_invalid_stage1(first)
    seen_packets = []

    def reviewer(packet):
        seen_packets.append(packet)
        if len(seen_packets) == 1:
            return [_sem_reject_finding()]
        return []

    result, svc = _run(novel, bad, first, first, second, semantic_reviewer=reviewer)
    assert result["executable"] is True, result.get("failure")
    admission = production.admit_production_plan(result["plan"], novel)
    assert admission["admitted"] is True
    assert len(svc.requests) == 4
    assert len(seen_packets) == 2
    a3_prompt = svc.requests[2].user_prompt
    assert "speaker_attribution_error" in a3_prompt
    assert "修订依据" in a3_prompt
    assert [r["next_action"] for r in records] == [
        "retry_stage1", "retry_stage1", "stage2_fill", "accept",
    ]


def test_r12_sem_reselect_llm_scenario2_second_review_failure_stops(records, monkeypatch):
    monkeypatch.setenv(route.SEMANTIC_REVIEW_ENV, "1")
    novel, first, second = _case()
    bad = _det_invalid_stage1(first)
    reject_one = {"findings": [_sem_reject_finding()]}
    reject_two = {"findings": [_sem_reject_finding(reason="二次复核仍发现归属问题", suggestion="再次核对原文")]}
    result, svc = _run(novel, bad, first, reject_one, first, reject_two, second)
    assert result["executable"] is False
    assert result["failure"]["code"] == "stage1_lock_invalid"
    assert len(svc.requests) == 5
    assert svc.schemas == [
        route.FACT_SCHEMA["name"],
        route.FACT_SCHEMA["name"],
        route.SEMANTIC_REVIEW_SCHEMA["name"],
        route.FACT_SCHEMA["name"],
        route.SEMANTIC_REVIEW_SCHEMA["name"],
    ]
    assert result["failure"]["attempts"][-1]["stage"] == "stage1_semantic_review"
    assert result["failure"]["attempts"][-1]["next_action"] == "stop"
    assert records[-1]["stage"] == "stage1_semantic_review"
    assert records[-1]["next_action"] == "stop"
    assert "3 次尝试" in result["failure"]["detail"]


def test_r12_sem_reselect_callable_scenario2_second_review_failure_stops(records):
    novel, first, second = _case()
    bad = _det_invalid_stage1(first)
    seen_packets = []

    def reviewer(packet):
        seen_packets.append(packet)
        return [_sem_reject_finding(suggestion="再次核对原文")]

    result, svc = _run(novel, bad, first, first, second, semantic_reviewer=reviewer)
    assert result["executable"] is False
    assert result["failure"]["code"] == "stage1_lock_invalid"
    assert len(svc.requests) == 3
    assert len(seen_packets) == 2
    assert records[-1]["stage_attempt"] == 3
    assert records[-1]["next_action"] == "stop"


def test_r12_sem_reselect_llm_scenario3_reselect_broken_deterministic_stops(records, monkeypatch):
    monkeypatch.setenv(route.SEMANTIC_REVIEW_ENV, "1")
    novel, first, second = _case()
    bad = _det_invalid_stage1(first)
    broken_roster = copy.deepcopy(first)
    broken_roster["characters"] = ["旁人"]
    reject_review = {"findings": [_sem_reject_finding()]}
    result, svc = _run(novel, bad, first, reject_review, broken_roster, {"findings": []}, second)
    assert result["executable"] is False
    assert result["failure"]["code"] == "stage1_lock_invalid"
    assert len(svc.requests) == 4
    assert svc.schemas == [
        route.FACT_SCHEMA["name"],
        route.FACT_SCHEMA["name"],
        route.SEMANTIC_REVIEW_SCHEMA["name"],
        route.FACT_SCHEMA["name"],
    ]
    assert records[-1]["stage"] == "stage1_lock"
    assert records[-1]["stage_attempt"] == 3
    assert records[-1]["next_action"] == "stop"
    assert "local_revision_protected_mutated" in result["acceptance"]["codes"]
    assert "invalid_speaker" not in result["acceptance"]["codes"]


def test_r12_sem_reselect_callable_scenario3_reselect_broken_deterministic_stops(records):
    novel, first, second = _case()
    bad = _det_invalid_stage1(first)
    seen_packets = []

    def reviewer(packet):
        seen_packets.append(packet)
        return [_sem_reject_finding()]

    result, svc = _run(novel, bad, first, bad, second, semantic_reviewer=reviewer)
    assert result["executable"] is False
    assert result["failure"]["code"] == "stage1_lock_invalid"
    assert len(svc.requests) == 3
    assert len(seen_packets) == 1
    assert records[-1]["stage_attempt"] == 3
    assert records[-1]["next_action"] == "stop"


def test_r12_sem_reselect_guard_deterministic_failures_never_extend_limit(records, monkeypatch):
    monkeypatch.setenv(route.SEMANTIC_REVIEW_ENV, "1")
    novel, first, _second = _case()
    bad = _det_invalid_stage1(first)
    result, svc = _run(novel, bad, bad)
    assert result["executable"] is False
    assert result["failure"]["code"] == "stage1_lock_invalid"
    assert len(svc.requests) == 2
    assert svc.schemas == [route.FACT_SCHEMA["name"], route.FACT_SCHEMA["name"]]

    seen_packets = []

    def reviewer(packet):
        seen_packets.append(packet)
        return []

    result2, svc2 = _run(novel, bad, bad, semantic_reviewer=reviewer)
    assert result2["executable"] is False
    assert result2["failure"]["code"] == "stage1_lock_invalid"
    assert len(svc2.requests) == 2
    assert seen_packets == []


def test_r12_sem_reselect_guard_semantic_retry_hard_cap(records, monkeypatch):
    monkeypatch.setenv(route.SEMANTIC_REVIEW_ENV, "1")
    novel, first, second = _case()
    reject_review = {"findings": [_sem_reject_finding()]}
    result, svc = _run(novel, first, reject_review, first, reject_review, second)
    assert result["executable"] is False
    assert result["failure"]["code"] == "stage1_lock_invalid"
    assert len(svc.requests) == 4
    assert svc.schemas == [
        route.FACT_SCHEMA["name"],
        route.SEMANTIC_REVIEW_SCHEMA["name"],
        route.FACT_SCHEMA["name"],
        route.SEMANTIC_REVIEW_SCHEMA["name"],
    ]

    seen_packets = []

    def reviewer(packet):
        seen_packets.append(packet)
        return [_sem_reject_finding()]

    result2, svc2 = _run(novel, first, first, semantic_reviewer=reviewer)
    assert result2["executable"] is False
    assert result2["failure"]["code"] == "stage1_lock_invalid"
    assert len(svc2.requests) == 2
    assert len(seen_packets) == 2


def test_r12_sem_reselect_guard_malformed_second_review_fails_closed(records, monkeypatch):
    monkeypatch.setenv(route.SEMANTIC_REVIEW_ENV, "1")
    novel, first, second = _case()
    bad = _det_invalid_stage1(first)
    reject_review = {"findings": [_sem_reject_finding()]}
    result, svc = _run(novel, bad, first, reject_review, first, {"findings": "bad"}, second)
    assert result["executable"] is False
    assert result["failure"]["code"] == "semantic_review_protocol_invalid"
    # Protocol errors use a separate bounded retry counter (REVIEW_PROTOCOL_RETRY_LIMIT=1)
    # instead of burning the substantive review/revision envelope: the malformed second
    # review is retried once with the next stub payload and then fails closed.
    assert len(svc.requests) == 6
    assert svc.schemas == [
        route.FACT_SCHEMA["name"],
        route.FACT_SCHEMA["name"],
        route.SEMANTIC_REVIEW_SCHEMA["name"],
        route.FACT_SCHEMA["name"],
        route.SEMANTIC_REVIEW_SCHEMA["name"],
        route.SEMANTIC_REVIEW_SCHEMA["name"],
    ]
    assert result["revision"]["review_envelope"] == {
        "substantive_used": 1,
        "substantive_limit": lpt.REVIEW_CALL_LIMIT,
        "protocol_used": 2,
        "protocol_retry_used": lpt.REVIEW_PROTOCOL_RETRY_LIMIT,
        "protocol_retry_limit": lpt.REVIEW_PROTOCOL_RETRY_LIMIT,
    }
    assert "semantic_review_protocol_error" in result["acceptance"]["codes"]
    assert records[-1]["next_action"] == "stop"


def test_r12_sem_reselect_guard_budget_cap_blocks_side_channel(records, monkeypatch):
    monkeypatch.setenv(route.SEMANTIC_REVIEW_ENV, "1")
    novel, first, second = _case()
    bad = _det_invalid_stage1(first)
    reject_review = {"findings": [_sem_reject_finding()]}
    # Preflight stops before sending the 4th call: after 3 sends only 1 call remains,
    # while the next Stage 1 request must reserve Stage 1 + review + Stage 2 (3 calls).
    svc = _Svc([bad, first, reject_review, first, {"findings": []}, second])
    budget = production.CallBudget(max_total_calls=4)
    result, _ = _run_with_precheck_budget(novel, svc, budget)
    assert result["executable"] is False
    assert result["failure"]["code"] == "planning_budget_insufficient"
    assert result["revision"]["stop_reason"] == "planning_budget_insufficient"
    assert len(svc.requests) == 3
    assert budget.total_model_calls == 3


def _run_with_precheck_budget(novel, svc, budget):
    from step01_script_gen import lightweight_plan as lw

    wrapped = production._BudgetedTextService(svc, budget, kind="lightweight_plan")
    result = lw.generate_lightweight_outline_result(
        novel, service=wrapped, budget_max=None,
        remaining_calls_fn=lambda: budget.remaining,
    )
    return result, svc


def test_budgeted_service_still_hard_rejects_exhaustion_without_side_channel():
    novel, first, second = _case()
    budget = production.CallBudget(max_total_calls=1)
    inner = _Svc([first, second])
    wrapped = production._BudgetedTextService(inner, budget, kind="lightweight_plan")
    from _text_gen import TextGenerationRequest

    req = TextGenerationRequest(system_prompt="s", user_prompt="u", max_tokens=8)
    assert wrapped.generate(req).success is True
    with pytest.raises(production.CallBudgetExhausted):
        wrapped.generate(req)
    assert len(inner.requests) == 1 and budget.total_model_calls == 1


def test_clipped_narration_requires_bound_review():
    novel, first, _ = _case()
    old = "此前从未有船获准通行。"
    head = "接到船主申请后港口复核员逐项核对了货船上的封条并登记全部到港的旅客"
    gap = "天色渐暗"
    tail = "直到三天以后港务处才批准第一艘船离开码头前往对岸交付已经约定的全部货物"
    source = f"{head}，{gap}，{tail}。"
    novel = novel.replace(old, source)
    _, menu = lpt._source_menu(novel, 15)
    ids = _ids(novel)
    fact = first["facts"][0]
    fact["source_ids"][-1] = ids[source]
    req = fact["requirements"][-1]
    req.update(statement="核对封条，三天以后才批准第一艘船离开。", anchor_id=ids[head])
    first["voice_picks"][0]["source_id"] = ids[head]
    prepared = route.prepare(first, novel, menu, 15, 680)
    packet = route.semantic_review_packet(prepared, novel)
    check, = packet["narration_checks"]["C"]
    assert tail in check["omitted_after"] and check["text"] == head
    assert "narration_proofs" in route.review_schema(packet)["schema"]["required"]
    assert "narration_proofs" not in route.SEMANTIC_REVIEW_SCHEMA["schema"]["required"]

    def review(proofs):
        return route.evaluate_semantic_review_payload(
            dict(findings=[], narration_proofs=proofs), prepared, novel_text=novel)

    proof = dict(requirement_id="C", voice_id=check["voice_id"], voice_excerpt=tail, explanation="核验")
    for proofs in ([], [proof], [dict(proof, voice_id="V1", voice_excerpt=head)]):
        assert review(proofs)["protocol_errors"]
    finding = dict(dimension="requirement_to_carrier", code="anchor_omits_key_conclusion",
                   fact_id="F", requirement_id="C", source_excerpt=tail, reason="缺少获准时间与结果",
                   suggestion="保留核验并补播批准时间与结果")
    result = route.evaluate_semantic_review_payload(
        dict(findings=[finding], narration_proofs=[]), prepared, novel_text=novel)
    assert result["issues"][0][:2] == ("anchor_omits_key_conclusion", "C")
    req["statement"] = "复核员核验封条并登记旅客。"
    prepared = route.prepare(first, novel, menu, 15, 680)
    proof.update(voice_excerpt=head, explanation="逐项核对与登记均已播出")
    assert review([proof])["is_legal_empty"]
    duplicate = review([proof, proof])
    assert duplicate["protocol_errors"] == [] and duplicate["is_legal_empty"]
    assert [item["action"] for item in duplicate["normalizations"]] == [
        "dropped_duplicate_proof",
    ]
    outside = review([dict(proof, requirement_id="B")])
    assert outside["protocol_errors"]
    errors = outside["protocol_errors"][0][2]
    assert "['C'] 缺少举证" in errors and "B 未列入" not in errors
    assert [item["action"] for item in outside["normalizations"]] == [
        "dropped_proof_outside_checks",
    ]
    assert "核对本项" in review([dict(proof, voice_excerpt=tail)])["protocol_errors"][0][2]
    reported_details = route._check_proofs_detailed(
        dict(narration_proofs=[proof]), prepared, novel, [finding])
    assert reported_details["errors"] == []
    assert [item["action"] for item in reported_details["normalizations"]] == [
        "dropped_proof_for_finding",
    ]
    fact["requirements"].append(dict(req, id="D", statement=tail, anchor_id=ids[tail + "。"]))
    first["voice_picks"].append(dict(requirement_id="D", source_id=ids[tail + "。"]))
    compiled = route.prepare(first, novel, menu, 15, 680)
    assert [u.text for u in compiled.lock.units][-2:] == [head, tail + "。"]


def test_skeleton_semantic_patch_exposes_exact_per_target_source(monkeypatch):
    from step01_script_gen import plan_voice_revision as revision

    monkeypatch.setattr(route, "carrier_skeleton_enabled", lambda: True)
    novel, draft, _ = _case()
    picks = {p["requirement_id"]: p["source_id"] for p in draft.pop("voice_picks")}
    for req in draft["facts"][0]["requirements"]:
        req["source_id"] = picks.get(req["id"], "")
    _, menu = lpt._source_menu(novel, 15)
    excerpt = "只有复核完成后才能放行。"
    problem = {"code": "anchor_omits_key_conclusion", "target_refs": {"requirement_ids": ["C"]},
               "evidence": {"source_excerpt": excerpt}}
    text = revision.build_local_revision_prompt(
        novel, draft, [problem], {"affected_fact_ids": ["F"]},
        menu=menu, cap=15, budget=680, contract_version="v2.1",
        allowed_ops=["resplit_affected_requirements"], target_req_ids=["C"],
    )
    assert "逐目标遗漏分工核对表" in text
    assert '"requirement_id":"C"' in text
    assert '"reviewer_source_excerpt":"' + excerpt + '"' in text
    assert '"current_broadcast":"此前从未有船获准通行。"' in text
    assert "每项至少一数组非空" in text
    assert "不要再用 patch_requirements 重复编辑" in text


def test_conclusion_patch_explains_audible_span_and_split():
    from step01_script_gen import plan_voice_revision as revision

    novel, draft, _ = _case()
    picks = {p["requirement_id"]: p["source_id"] for p in draft.pop("voice_picks")}
    for req in draft["facts"][0]["requirements"]:
        req["source_id"] = picks.get(req["id"], "")
    _, menu = lpt._source_menu(novel, 15)

    def prompt(code, ops):
        return revision.build_local_revision_prompt(
            novel, draft, [{"code": code}], {"affected_fact_ids": ["F"]},
            menu=menu, cap=15, budget=680, contract_version="v2.1", allowed_ops=ops,
        )

    code = "anchor_omits_key_conclusion"
    ops = ["resplit_affected_requirements"]
    text = prompt(code, ops)
    assert "只播 source_id" in text and "完全落在该段内" in text
    assert "保留全部旧 source_ids" in text and "to_ids 列拆后两个不同 ID" in text
    assert "只播 source_id" not in prompt(code, ["fix_requirement_speaker"])
    assert "只播 source_id" not in prompt("voice_unrepresentable", ops)

def test_native_episode_audit_scope_projects_only_verified_local_beats(records):
    from shared import presentation_contract as pc
    from step01_script_gen import episode_split
    from step01_script_gen.audit import _compact_plan_for_audit, _audit_context_block, _delta_audit_context_block, _verify_only_context_block

    novel, first, second = _case()
    result, _ = _run(novel, first, second)
    assert result["executable"], result.get("failure")
    base = result["plan"]
    parent, errors = pc.view_from_plan(base)
    assert not errors
    selected = parent["beats"][:2]
    spec = dict(episode_index=1, events=parent["frozen_events"], event_indices=[0],
                beats=selected, beat_uids=[b["uid"] for b in selected], fatal_victims=[])
    child = episode_split.build_episode_subplan(base, spec, novel, episode_count=2)
    unchanged = copy.deepcopy(child)
    compact = _compact_plan_for_audit(child, novel)
    assert child == unchanged
    assert "voice_contract" not in compact
    assert compact["required_facts"] == child["required_facts"]
    assert compact["voice_units"] == child["voice_units"]
    scope = compact["episode_audit_scope"]
    assert scope["parent_to_local_beats"] == {b["uid"]: i for i, b in enumerate(selected, 1)}
    assert scope["events"][0]["later_parent_beats"] == [b["uid"] for b in parent["beats"][2:]]
    assert compact["main_events"] != child["main_events"]
    assert compact["end_hook"] == selected[-1]["text"]
    assert scope["current_fact_uids"] == child["fact_uids"]
    for prompt in (_audit_context_block(novel, child, {"shots": []}),
                   _delta_audit_context_block(novel, child, {"shots": []}, {1}),
                   _verify_only_context_block(novel, child, {"shots": []}, changed_shots={1})):
        assert "episode_audit_scope" in prompt and '"voice_contract"' not in prompt
        assert novel in prompt
    from step01_v2.production import build_author_user_prompt
    from shared.plan_cache import plan_digest

    def author_packet(plan):
        bundle = {"plan": plan, "plan_sha256": plan_digest(plan), "beats": selected,
                  "voice_index": [], "required_facts": plan["required_facts"]}
        prompt = build_author_user_prompt(identity={}, novel_text=novel, plan_bundle=bundle)
        return json.loads(prompt[prompt.index("{", prompt.index("单镜时长")):prompt.index("\n\n# 本章小说原文")])

    packet = author_packet(child)
    assert packet["chapter_hook"]["end_hook"] == compact["end_hook"]
    assert packet["episode_context"]["events"] == compact["main_events"]
    assert packet["episode_context"]["parent_beats"] == child["episode_context"]["parent_beats"]
    assert packet["plan_sha256"] == plan_digest(unchanged)
    assert child == unchanged
    forged = copy.deepcopy(child)
    forged["episode_context"]["parent_beats"][0] = parent["beats"][-1]["uid"]
    with pytest.raises((ValueError, route.VoiceCompileError)):
        _compact_plan_for_audit(forged, novel)
    with pytest.raises((ValueError, route.VoiceCompileError)):
        author_packet(forged)
