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
    with pytest.raises(production.CallBudgetExhausted):
        production.prepare_frozen_plan(novel, service=limited, budget=production.CallBudget(1))
    assert len(limited.requests) == 1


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


@pytest.mark.parametrize("case", ["missing", "unknown", "wrong_span", "wrong_speaker", "silent"])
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
        first["facts"][0]["requirements"][2]["delivery"] = "visual"
        first["voice_picks"].pop(0)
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
    for i, b in enumerate(second["shot_beats"], 1):
        source = b["source"]
        voice = ""
        if b["speaker"]:
            voice = "V" + b["carrier"][2:]
            source = second["dialogue_lines"][int(voice[1:]) - 1]
        victims = [x["name"] for x in second["beat_fatal_victims"] if x["beat_index"] == i]
        beats.append(dict(event_id=b["event_id"], source_id=ids[source], text=b["text"],
                          purpose=b["purpose"], voice_id=voice, visual_ids=[], fatal_victims=victims))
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
    result, svc = _run(novel, bad, first, second)
    assert result["executable"] and bad == before
    codes = [p["code"] for p in records[0]["problems_out"]]
    assert codes == ["voice_missing_anchor" if fix_pick else "voice_quote_missing", "voice_requirement_missing"]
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
    result, svc = _run(novel, bad, first, second)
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
    assert [p["code"] for p in issues] == ["voice_outside_fact", "voice_requirement_missing"]
    retry = svc.requests[1].user_prompt
    assert "requirement_id=A" in retry and f"anchor_id={part}[" in retry and "C  narration" in retry


def test_reject_invented_dialogue_and_retry_before_lock(records):
    novel, first, second = _case()
    bad = copy.deepcopy(first)
    bad["facts"][0]["requirements"][2].update(delivery="spoken", speaker="值班员")
    result, service = _run(novel, bad, first, second)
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
    spec = dict(episode_index=2, events=[tail], event_indices=[2], beats=[beat],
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

    def capture(path, schedule, plans, *args):
        out.update(schedule=schedule, plans=plans)
        return {"status": "offline"}

    monkeypatch.setattr(episodes, "dispatch", capture)
    production.run_v2_chapter_pipeline(identity=identity, novel_text=novel, chapter_dir=tmp_path / "chapter_001",
                                       plan=base, expected_plan_sha256=plan_digest(base), max_total_calls=1)
    plans = out["plans"]
    schedule = out["schedule"]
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

