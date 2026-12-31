"""Route A v2 WP13/WP14 offline counterexamples (C2-1 .. C2-5, 0 real calls)."""
from __future__ import annotations

import copy
import json

import pytest

from shared import config
from step01_script_gen import episode_split as es
from step01_script_gen import lightweight_plan as lw
from step01_script_gen import lightweight_plan_two_stage as lpt
from step01_script_gen import plan_voice_revision as pvr
from step01_script_gen import plan_voice_route as route
from step01_v2 import episodes, production
from tests.step01_script_gen.test_r12_routeA_batch2_two_stage_runner import _Svc

pytestmark = pytest.mark.v2_request

CAP = 15.0
BUDGET = 680.0


@pytest.fixture
def chat_env(monkeypatch):
    monkeypatch.setenv(lpt.TWO_STAGE_ENV, "1")
    monkeypatch.setenv(route.ENV, "1")
    monkeypatch.setenv("EPISODE_SPLIT_ENABLED", "1")
    for key in ("EPISODE_MIN_SEC", "EPISODE_TARGET_COMFORT_SEC", "EPISODE_HARD_MAX_SEC", "EPISODE_MAX_COUNT"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(config, "DURATION_MAX_SEC", 170)
    monkeypatch.setattr("step01_script_gen.outline.round_archive_writer", lambda: None)
    return es.episode_split_settings()


def _ref_of(novel, menu, text):
    for key, (start, end) in menu.items():
        if novel[start:end] == text:
            return key
    raise AssertionError(f"menu ref not found for {text!r}")


# ---------------------------------------------------------------------------
# C2-1: actual episode capacity terminal gate + tier 2 / tier 3 attribution
# ---------------------------------------------------------------------------

def _capacity_payload(k_counts):
    events, facts, dialogue_lines, beats, bindings, novel_parts = [], [], [], [], [], []
    beat_no = 0
    for i, k in enumerate(k_counts, 1):
        ev, fid = f"E{i}", f"F{i}"
        events.append({"id": ev, "summary": f"第{i}次巡检交接。", "kind": "推进"})
        line = f"甲逐项核对第{i}组观测记录并确认交接完毕。"
        quote = f"甲说道：“{line}”"
        novel_parts.append(quote)
        facts.append({"id": fid, "event_id": ev, "claim": f"甲确认第{i}组记录交接完毕。",
                      "carrier_mode": "voice", "evidence_spans": [line]})
        dialogue_lines.append(line)
        beat_no += 1
        beats.append({"event_id": ev, "text": f"甲在观测站确认第{i}组记录。", "purpose": "确认交接",
                      "source": quote, "carrier": f"台词{i}", "speaker": "甲"})
        bindings.append({"fact_id": fid, "carriers": [f"B{beat_no}/台词{i}"]})
        for j in range(1, k + 1):
            src = f"甲在观测站记录第{i}组第{j}项读数。"
            novel_parts.append(src)
            beat_no += 1
            beats.append({"event_id": ev, "text": src, "purpose": "补充现场画面",
                          "source": src, "carrier": "画面", "speaker": ""})
    novel = "\r\n".join(novel_parts)
    stage1 = {"characters": ["甲"], "events": events, "facts": facts, "fatal_victims": []}
    stage2 = {"shot_beats": beats, "dialogue_lines": dialogue_lines, "narration_lines": [],
              "fact_bindings": bindings, "beat_fatal_victims": [], "end_hook": "", "hook_spoken": []}
    return novel, stage1, stage2


def _tier3_payload():
    events, facts, dialogue_lines, beats, bindings, novel_parts = [], [], [], [], [], []
    fill = "甲乙丙丁戊己庚辛壬癸子丑寅卯辰巳午未申酉戌亥天地玄黄宇宙洪荒日月盈昃辰宿列张寒来暑往秋收冬藏"
    beat_no = 0
    for i in range(1, 6):
        ev = f"E{i}"
        events.append({"id": ev, "summary": f"第{i}组海图核对完成。", "kind": "推进"})
        for j in range(1, 11):
            line = ("值班员核对第%s组第%s项潮汐记录并确认交接" % (i, j)) + fill[:25]
            quote = f"值班员说道：“{line}”"
            novel_parts.append(quote)
            fid = f"F{(i - 1) * 10 + j}"
            facts.append({"id": fid, "event_id": ev, "claim": f"值班员确认{i}-{j}项记录。",
                          "carrier_mode": "voice", "evidence_spans": [line]})
            dialogue_lines.append(line)
            beat_no += 1
            beats.append({"event_id": ev, "text": f"值班员核对第{i}组第{j}项记录。", "purpose": "核对记录",
                          "source": quote, "carrier": f"台词{beat_no}", "speaker": "值班员"})
            bindings.append({"fact_id": fid, "carriers": [f"B{beat_no}/台词{beat_no}"]})
    novel = "\r\n".join(novel_parts)
    stage1 = {"characters": ["值班员"], "events": events, "facts": facts, "fatal_victims": []}
    stage2 = {"shot_beats": beats, "dialogue_lines": dialogue_lines, "narration_lines": [],
              "fact_bindings": bindings, "beat_fatal_victims": [], "end_hook": "", "hook_spoken": []}
    return novel, stage1, stage2


def test_c2_1_tier2_stage2_overflow_blocked_then_trimmed_plan_passes(chat_env, monkeypatch):
    monkeypatch.delenv(route.ENV, raising=False)
    # WP3: 34 per event has a valid internal-boundary packing; 44 genuinely
    # exceeds four episodes even after legal beat-boundary repacking.
    novel, stage1, heavy_stage2 = _capacity_payload([44, 44, 44, 44, 44])
    svc = _Svc([stage1, heavy_stage2, heavy_stage2])
    res = lw.generate_lightweight_outline_result(novel, service=svc, budget_max=BUDGET)
    assert res["executable"] is False
    assert res["failure"]["code"] == "stage2_fill_invalid"
    problems = res["acceptance"]["problems"]
    capacity = [p for p in problems if p.get("code") == "stage2_episode_capacity_overflow"]
    assert capacity, problems
    problem = capacity[0]
    assert problem["owner"] == "stage2" and problem["category"] == "episode_capacity"
    assert problem["evidence"]["episode_count"] == 5 > problem["evidence"]["max_count"]
    assert problem["evidence"]["minimal_bins"] <= problem["evidence"]["max_count"]
    assert problem["evidence"]["redundant_silent_beats"]
    assert "reduce_redundant_silent_beats" in problem["legal_actions"]["allowed_ops"]
    diag = res["revision"]["episode_capacity"]
    assert diag["owner"] == "stage2" and diag["overflow"] is True
    assert diag["voice_only_bins"] <= chat_env["max_count"]

    trimmed_novel, trimmed_stage1, trimmed_stage2 = _capacity_payload([24, 24, 24, 24, 8])
    svc2 = _Svc([trimmed_stage1, trimmed_stage2])
    res2 = lw.generate_lightweight_outline_result(trimmed_novel, service=svc2, budget_max=BUDGET)
    assert res2["executable"] is True, res2.get("failure")
    plan = res2["plan"]
    schedule = es.plan_episodes(trimmed_novel, plan)
    assert schedule["episode_count"] == 4 <= chat_env["max_count"]
    assert all(ep["est_sec"] <= chat_env["hard_max_sec"] for ep in schedule["episodes"])
    adapter_schedule, subplans = episodes.prepare_episodes(
        plan, trimmed_novel, {"book_index": 1, "book_name": "匿名观测卷", "chapter_index": 1}, "",
    )
    assert adapter_schedule["episode_count"] == len(subplans) == 4
    for sub in subplans:
        assert production.admit_production_plan(sub, trimmed_novel)["admitted"] is True


def test_c2_1_tier3_stage1_voice_pressure_attributed_without_deleting_obligations(chat_env, monkeypatch):
    monkeypatch.delenv(route.ENV, raising=False)
    # Deliberately tighter fixture capacity (not production limits): the original
    # five-event case fits after WP3's actual beat-boundary repack.
    monkeypatch.setenv("EPISODE_TARGET_COMFORT_SEC", "120")
    monkeypatch.setenv("EPISODE_HARD_MAX_SEC", "140")
    monkeypatch.setenv("EPISODE_MAX_COUNT", "3")
    chat_env = es.episode_split_settings()
    novel, stage1, stage2 = _tier3_payload()
    svc = _Svc([stage1, stage2])
    res = lw.generate_lightweight_outline_result(novel, service=svc, budget_max=BUDGET)
    assert res["executable"] is False
    assert res["failure"]["code"] == "stage2_fill_invalid"
    problems = res["acceptance"]["problems"]
    capacity = [p for p in problems if p.get("code") == "stage1_episode_capacity_overflow"]
    assert capacity, problems
    problem = capacity[0]
    assert problem["owner"] == "stage1" and problem["category"] == "episode_capacity"
    assert problem["stable_refs"]["event_ids"]
    assert problem["stable_refs"]["fact_ids"]
    assert problem["evidence"]["required_reduction_sec"] > 0
    assert problem["evidence"]["pressure_events"][0]["event_id"]
    assert problem["evidence"]["pressure_events"][0]["fact_ids"]
    assert problem["legal_actions"]["resplit_required"] is True
    assert "delete_obligations" not in problem["legal_actions"]["allowed_ops"]
    assert set(problem["legal_actions"]["allowed_ops"]) == {
        "replace_affected_facts", "resplit_affected_requirements", "refine_affected_picks",
    }
    diag = res["revision"]["episode_capacity"]
    assert diag["owner"] == "stage1" and diag["minimal_bins"] > chat_env["max_count"]
    assert diag["redundant_silent_beat_count"] == 0
    # Stage 1 itself was valid: capacity pressure belongs to Stage 2 terminal attribution.
    assert len(stage1["facts"]) == 50


# ---------------------------------------------------------------------------
# C2-2: soft scale metrics never reject a dense legal chapter
# ---------------------------------------------------------------------------

def _dense_voice_fixture():
    base = "逐项核对百叶箱温度计与风向标读数并记录交接结果"
    lines = [f"第{i:02d}号气象站" + base * 2 for i in range(1, 16)]
    novel = "".join(f"值班员说：“{body}”" for body in lines)
    _, menu = lpt._source_menu(novel, CAP)
    events = [
        {"id": "E1", "summary": "核对前七组气象数据。", "kind": "推进"},
        {"id": "E2", "summary": "核对后八组气象数据。", "kind": "推进"},
    ]
    facts, picks, beats = [], [], []
    for i, body in enumerate(lines, 1):
        ref = _ref_of(novel, menu, body)
        ev = "E1" if i <= 7 else "E2"
        facts.append({
            "id": f"F{i}", "event_id": ev, "claim": f"值班员确认第{i}项读数。",
            "source_ids": [ref],
            "requirements": [{
                "id": f"R{i}", "statement": f"确认第{i}项读数。", "anchor_id": ref,
                "delivery": "spoken", "speaker": "值班员",
            }],
        })
        picks.append({"requirement_id": f"R{i}", "source_id": ref})
        beats.append({
            "event_id": ev, "text": f"值班员核对第{i}项记录。", "purpose": "核对记录",
            "source_id": ref, "voice_id": f"V{i}", "visual_ids": [], "fatal_victims": [],
        })
    stage1 = {"characters": ["值班员"], "events": events, "fatal_victims": [], "facts": facts, "voice_picks": picks}
    stage2 = {"unsupported_fact_ids": [], "shot_beats": beats, "end_hook": "", "hook_voice_ids": []}
    return novel, stage1, stage2


def test_c2_2_soft_metrics_record_high_density_without_rejection(chat_env):
    novel, stage1, stage2 = _dense_voice_fixture()
    _, menu = lpt._source_menu(novel, CAP)
    prepared = route.prepare(stage1, novel, menu, CAP, BUDGET)
    metrics = pvr.compute_stage1_scale_metrics(prepared, budget_max=BUDGET, episode_cfg=chat_env)
    assert metrics["fact_count"] == 15 > metrics["soft_fact_band"][1] == 12
    assert "fact_count_above_soft_band" in metrics["soft_warnings"]
    assert metrics["voice_total_sec"] > 150
    assert metrics["episode_cfg"]["hard_max_sec"] == 170

    svc = _Svc([stage1, stage2])
    res = lw.generate_lightweight_outline_result(novel, service=svc, budget_max=BUDGET)
    assert res["executable"] is True, res.get("failure")
    recorded = res["revision"]["scale_metrics"]
    assert recorded["fact_count"] == 15
    assert "fact_count_above_soft_band" in recorded["soft_warnings"]
    schedule = es.plan_episodes(novel, res["plan"])
    assert schedule["episode_count"] == 2 <= chat_env["max_count"]


# ---------------------------------------------------------------------------
# WP14 anonymous local revision fixture
# ---------------------------------------------------------------------------

def _local_revision_fixture():
    clauses = [
        "钟表匠逐一校准了柜台里陈列的十七只怀表游丝与摆轮间隙",
        "又核对了工坊后院存放的齿轮库存与黄铜发条规格型号",
        "最后把本周接取的修理单据按客人姓氏与取件日期重新登记",
    ]
    quote = "，".join(clauses) + "。"
    short1 = "钟表匠把卷帘门缓缓推开。"
    short2 = "学徒把黄铜钥匙搁在柜台角落。"
    short3 = "墙上挂钟敲响了整点报时。"
    short4 = "学徒列出今天要取走的怀表名单。"
    filler = "".join(f"窗台上的旧零件盒贴着第{i}号标签。" for i in range(1, 81))
    novel = (
        "钟表匠向学徒交代：“" + quote + "”" + short1
        + "学徒说：“" + short2 + "”" + short3
        + "学徒说：“" + short4 + "”" + filler
    )
    table, menu = lpt._source_menu(novel, CAP)
    quote_ref = _ref_of(novel, menu, quote)
    alts = [k for k in menu if k.startswith(quote_ref + ".")]
    assert len(alts) >= 2
    r1 = _ref_of(novel, menu, short1)
    r2 = _ref_of(novel, menu, short2)
    r3 = _ref_of(novel, menu, short3)
    r4 = _ref_of(novel, menu, short4)
    baseline = {
        "characters": ["钟表匠", "学徒"],
        "events": [{"id": "E1", "summary": "钟表匠在工坊交代校准与登记事项。", "kind": "推进"}],
        "fatal_victims": [],
        "facts": [
            {"id": "F1", "event_id": "E1", "claim": "墙上挂钟整点报时。", "source_ids": [r3],
             "requirements": [{"id": "R1", "statement": "挂钟整点报时。", "anchor_id": r3,
                               "delivery": "narration", "speaker": ""}]},
            {"id": "F2", "event_id": "E1", "claim": "钟表匠推开卷帘门。", "source_ids": [r1],
             "requirements": [{"id": "R2", "statement": "推开卷帘门。", "anchor_id": r1,
                               "delivery": "narration", "speaker": ""}]},
            {"id": "F3", "event_id": "E1", "claim": "钟表匠交代校准怀表并核对齿轮与修理单据。",
             "source_ids": [quote_ref],
             "requirements": [
                 {"id": "R3", "statement": "校准怀表游丝并核对齿轮库存。", "anchor_id": alts[0],
                  "delivery": "spoken", "speaker": "钟表匠"},
                 {"id": "R4", "statement": "按姓氏与日期登记修理单据。", "anchor_id": alts[1],
                  "delivery": "spoken", "speaker": "钟表匠"},
             ]},
            {"id": "F4", "event_id": "E1", "claim": "学徒把黄铜钥匙搁在柜台。", "source_ids": [r2],
             "requirements": [{"id": "R5", "statement": "学徒放下黄铜钥匙。", "anchor_id": r2,
                               "delivery": "spoken", "speaker": "学徒"}]},
            {"id": "F5", "event_id": "E1", "claim": "学徒列出取表名单。", "source_ids": [r4],
             "requirements": [{"id": "R6", "statement": "学徒列出取表名单。", "anchor_id": r4,
                               "delivery": "spoken", "speaker": "学徒"}]},
        ],
        "voice_picks": [
            {"requirement_id": "R1", "source_id": r3},
            {"requirement_id": "R2", "source_id": r1},
            {"requirement_id": "R3", "source_id": alts[0]},
            {"requirement_id": "R4", "source_id": alts[1]},
            {"requirement_id": "R5", "source_id": r2},
            {"requirement_id": "R6", "source_id": r4},
        ],
    }
    return {
        "novel": novel, "table": table, "menu": menu, "baseline": baseline,
        "quote_ref": quote_ref, "alts": alts, "refs": {"r1": r1, "r2": r2, "r3": r3, "r4": r4},
    }


def _fixed_patch(fixture):
    alts = fixture["alts"]
    quote_ref = fixture["quote_ref"]
    return {
        "replace_facts": [{
            "id": "F3", "event_id": "E1",
            "claim": "钟表匠交代校准怀表并核对齿轮与修理单据。", "source_ids": [quote_ref],
            "requirements": [
                {"id": "R3", "statement": "校准怀表游丝并核对齿轮库存。", "anchor_id": alts[0],
                 "delivery": "spoken", "speaker": "钟表匠"},
                {"id": "R4", "statement": "按姓氏与日期登记修理单据。", "anchor_id": alts[0],
                 "delivery": "spoken", "speaker": "钟表匠"},
            ],
        }],
        "replace_voice_picks": [
            {"requirement_id": "R3", "source_id": alts[0]},
            {"requirement_id": "R4", "source_id": alts[0]},
        ],
        "update_characters": [],
        "update_fatal_victims": [],
    }


def _build_voice_stage2(prepared, menu):
    events = prepared.projected["events"]
    event_ids = [str(ev["id"]) for ev in events]
    beats = []
    for unit in prepared.lock.units:
        covers = [
            (end - start, key) for key, (start, end) in menu.items()
            if start <= unit.span.start and unit.span.end <= end
        ]
        covers.sort()
        beats.append({
            "event_id": unit.event_id, "text": "画面呈现对应工坊事项。", "purpose": "承载锁定声音",
            "source_id": covers[0][1], "voice_id": f"V{unit.sequence}",
            "visual_ids": [], "fatal_victims": [],
        })
    for ev in event_ids:
        if not any(b["event_id"] == ev for b in beats):
            beats.append({
                "event_id": ev, "text": "画面呈现对应工坊事项。", "purpose": "覆盖事件",
                "source_id": next(iter(menu)), "voice_id": "", "visual_ids": [], "fatal_victims": [],
            })
    return {"unsupported_fact_ids": [], "shot_beats": beats, "end_hook": "", "hook_voice_ids": []}


def _baseline_problems(fixture):
    with pytest.raises(route.PickErrors) as exc_info:
        route.prepare(fixture["baseline"], fixture["novel"], fixture["menu"], CAP, BUDGET)
    problems = exc_info.value.problems
    assert problems
    return problems


# ---------------------------------------------------------------------------
# C2-3: precise single-fact local revision preserves protected range
# ---------------------------------------------------------------------------

def test_c2_3_local_revision_fixes_single_fact_and_keeps_protected_byte_identical(chat_env):
    fixture = _local_revision_fixture()
    baseline = fixture["baseline"]
    problems = _baseline_problems(fixture)
    assert {p["code"] for p in problems} == {"voice_unrepresentable"}
    assert all(
        {"category", "code", "owner", "path", "stable_refs", "evidence", "legal_actions",
         "protected_deps", "scale_delta", "reverify_requires", "reason", "detail"} <= p.keys()
        for p in problems
    )
    assert problems[0]["owner"] == "stage1" and problems[0]["category"] == "timing_compatibility"
    assert pvr.can_use_local_revision(baseline, problems) is True
    scope = pvr.localize_baseline_scope(baseline, problems)
    assert scope["affected_fact_ids"] == ["F3"]
    assert scope["protected_fact_ids"] == ["F1", "F2", "F4", "F5"]
    assert scope["affected_req_ids"] == ["R3", "R4"]

    prompt = pvr.build_local_revision_prompt(
        fixture["novel"], baseline, problems, scope,
        menu=fixture["menu"], cap=CAP, budget=BUDGET,
    )
    assert "replace_facts" in prompt and "replace_voice_picks" in prompt
    assert "学徒放下黄铜钥匙。" not in prompt  # protected requirement details stay out
    full_prompt = (
        route.FACT_PROMPT + f"\n单镜 {CAP:g} 秒，全章声音上限 {BUDGET:g} 秒。\n原文表\n"
        + fixture["table"]
    )
    assert len(prompt) < len(full_prompt)

    patch = _fixed_patch(fixture)
    applied = pvr.apply_local_patch(
        baseline, patch,
        affected_fact_ids=scope["affected_fact_ids"],
        protected_fact_ids=scope["protected_fact_ids"],
        protected_req_ids=scope["protected_req_ids"],
    )
    clone = applied["stage1"]
    baseline_facts = {f["id"]: f for f in baseline["facts"]}
    clone_facts = {f["id"]: f for f in clone["facts"]}
    for fid in scope["protected_fact_ids"]:
        assert clone_facts[fid] == baseline_facts[fid]
    baseline_protected_picks = [
        p for p in baseline["voice_picks"] if p["requirement_id"] in scope["protected_req_ids"]
    ]
    clone_protected_picks = [
        p for p in clone["voice_picks"] if p["requirement_id"] in scope["protected_req_ids"]
    ]
    assert clone_protected_picks == baseline_protected_picks
    assert clone_facts["F3"]["requirements"][0]["anchor_id"] == fixture["alts"][0]
    prepared = route.prepare(clone, fixture["novel"], fixture["menu"], CAP, BUDGET)
    locked, clone_probs = lpt.validate_stage1_lock(
        prepared.projected, fixture["novel"], budget_max=BUDGET, shot_cap=CAP,
    )
    assert locked is not None and clone_probs == []
    decision = pvr.adoption_decision(
        problems, clone_probs,
        protected_fact_ids=scope["protected_fact_ids"],
        protected_req_ids=scope["protected_req_ids"],
    )
    assert decision["adopt"] is True

    # End-to-end runner path: bad Stage 1 -> local patch -> Stage 2.
    svc = _Svc([baseline, patch, _build_voice_stage2(prepared, fixture["menu"])])
    res = lw.generate_lightweight_outline_result(
        fixture["novel"], service=svc, budget_max=BUDGET,
        semantic_reviewer=lambda packet: [],
    )
    assert res["executable"] is True, res.get("failure")
    assert [str((r.json_schema or {}).get("name") or "") for r in svc.requests] == [
        route.FACT_SCHEMA["name"], "voice_lock_local_patch", route.BEAT_SCHEMA["name"],
    ]
    second_prompt = svc.requests[1].user_prompt
    assert "replace_facts" in second_prompt and "学徒放下黄铜钥匙。" not in second_prompt
    plan = res["plan"]
    assert "钟表匠逐一校准了柜台里陈列的十七只怀表游丝与摆轮间隙，又核对了工坊后院存放的齿轮库存与黄铜发条规格型号" in plan["dialogue_lines"]
    assert "学徒把黄铜钥匙搁在柜台角落。" in plan["dialogue_lines"]
    assert "学徒列出今天要取走的怀表名单。" in plan["dialogue_lines"]


# ---------------------------------------------------------------------------
# C2-4: out-of-scope / deletion / protected mutation / no-progress rollback
# ---------------------------------------------------------------------------

def test_c2_4_local_revision_guards_rollback_and_no_progress(chat_env):
    fixture = _local_revision_fixture()
    baseline = copy.deepcopy(fixture["baseline"])
    problems = _baseline_problems(fixture)
    scope = pvr.localize_baseline_scope(baseline, problems)
    baseline_snapshot = json.dumps(baseline, ensure_ascii=False, sort_keys=True)
    kwargs = dict(
        affected_fact_ids=scope["affected_fact_ids"],
        protected_fact_ids=scope["protected_fact_ids"],
        protected_req_ids=scope["protected_req_ids"],
    )

    # 1) Attempt to modify unauthorized protected F1 -> out_of_scope.
    bad_scope = _fixed_patch(fixture)
    bad_scope["replace_facts"].append(copy.deepcopy(baseline["facts"][0]))
    with pytest.raises(pvr.LocalRevisionError) as exc_scope:
        pvr.apply_local_patch(baseline, bad_scope, **kwargs)
    assert exc_scope.value.code == "local_revision_out_of_scope"
    assert json.dumps(baseline, ensure_ascii=False, sort_keys=True) == baseline_snapshot

    # 2) Omitting affected F3 (delete fact attempt) -> fact_deleted.
    deleted = _fixed_patch(fixture)
    deleted["replace_facts"] = []
    deleted["replace_voice_picks"] = []
    with pytest.raises(pvr.LocalRevisionError) as exc_deleted:
        pvr.apply_local_patch(baseline, deleted, **kwargs)
    assert exc_deleted.value.code == "local_revision_fact_deleted"
    assert json.dumps(baseline, ensure_ascii=False, sort_keys=True) == baseline_snapshot

    # 3) Unauthorized reorder_event_ids when no order problem exists.
    reorder = _fixed_patch(fixture)
    reorder["reorder_event_ids"] = ["E1"]
    with pytest.raises(pvr.LocalRevisionError) as exc_reorder:
        pvr.apply_local_patch(baseline, reorder, **kwargs)
    assert exc_reorder.value.code == "local_revision_out_of_scope"

    # 4) Protected pick mutation -> protected_mutated.
    pick_mut = _fixed_patch(fixture)
    pick_mut["replace_voice_picks"].append({"requirement_id": "R1", "source_id": fixture["refs"]["r3"]})
    with pytest.raises(pvr.LocalRevisionError) as exc_pick:
        pvr.apply_local_patch(baseline, pick_mut, **kwargs)
    assert exc_pick.value.code == "local_revision_protected_mutated"

    # 5) Fixing F3 but introducing a new error on protected F1 -> adoption rejects/protected_mutated.
    protected_regression = pvr.enrich_problem(
        {"code": "invalid_speaker", "path": "R1", "reason": "受保护事实出现说话人错误"},
        baseline,
    )
    decision = pvr.adoption_decision(
        problems, [protected_regression],
        protected_fact_ids=scope["protected_fact_ids"],
        protected_req_ids=scope["protected_req_ids"],
    )
    assert decision["adopt"] is False
    assert decision["code"] == "local_revision_protected_mutated"

    # 6) Patch that does not resolve original target problem -> no progress, rollback.
    same_problem = [
        pvr.enrich_problem(dict(p), baseline) for p in problems
    ]
    no_progress = pvr.adoption_decision(
        problems, same_problem,
        protected_fact_ids=scope["protected_fact_ids"],
        protected_req_ids=scope["protected_req_ids"],
    )
    assert no_progress["adopt"] is False and no_progress["code"] == "local_revision_no_progress"

    # Runner path: second answer patch deletes F3 -> rollback keeps original blocker.
    svc = _Svc([baseline, deleted])
    res = lw.generate_lightweight_outline_result(
        fixture["novel"], service=svc, budget_max=BUDGET,
    )
    assert res["executable"] is False
    codes = set(res["acceptance"]["codes"])
    assert "local_revision_fact_deleted" in codes
    assert "voice_unrepresentable" in codes
    assert "stage1_lock_invalid" == res["failure"]["code"]


# ---------------------------------------------------------------------------
# C2-5: program-maintained stable surrogate IDs with atomic pick sync
# ---------------------------------------------------------------------------

def test_c2_5_stable_requirement_id_renumbering_and_atomic_pick_sync():
    novel = "甲说：“先核对码头的货物清单。”甲说：“再清点仓库的备用钥匙。”甲说：“最后封存今天的值班记录。”"
    _, menu = lpt._source_menu(novel, CAP)
    qa = _ref_of(novel, menu, "先核对码头的货物清单。")
    qb = _ref_of(novel, menu, "再清点仓库的备用钥匙。")
    qc = _ref_of(novel, menu, "最后封存今天的值班记录。")
    baseline = {
        "characters": ["甲"],
        "events": [{"id": "E1", "summary": "甲依次交代清单、钥匙与值班记录。", "kind": "推进"}],
        "fatal_victims": [],
        "facts": [
            {"id": "F1", "event_id": "E1", "claim": "核对码头货物清单。", "source_ids": [qa],
             "requirements": [{"id": "R1", "statement": "核对货物清单。", "anchor_id": qa,
                               "delivery": "spoken", "speaker": "甲"}]},
            {"id": "F2", "event_id": "E1", "claim": "清点备用钥匙并封存值班记录。", "source_ids": [qb, qc],
             "requirements": [
                 {"id": "R2", "statement": "清点备用钥匙。", "anchor_id": qb,
                  "delivery": "spoken", "speaker": "甲"},
                 {"id": "R3", "statement": "封存值班记录。", "anchor_id": qc,
                  "delivery": "spoken", "speaker": "甲"},
             ]},
        ],
        "voice_picks": [
            {"requirement_id": "R1", "source_id": qa},
            {"requirement_id": "R2", "source_id": qb},
            {"requirement_id": "R3", "source_id": qc},
        ],
    }
    route.prepare(baseline, novel, menu, CAP, BUDGET)
    scope = pvr.localize_baseline_scope(
        baseline, [{"code": "voice_unrepresentable", "owner": "stage1", "stable_refs": {"fact_ids": ["F2"]}}],
    )
    assert scope["affected_fact_ids"] == ["F2"]
    assert scope["protected_req_ids"] == ["R1"]

    # Split F2's R2 into two requirements; model reuses protected F1's R1 id.
    patch = {
        "replace_facts": [{
            "id": "F2", "event_id": "E1", "claim": "清点备用钥匙并封存值班记录。",
            "source_ids": [qb, qc],
            "requirements": [
                {"id": "R1", "statement": "先清点备用钥匙。", "anchor_id": qb,
                 "delivery": "spoken", "speaker": "甲"},
                {"id": "R2", "statement": "再核对钥匙数量。", "anchor_id": qb,
                 "delivery": "spoken", "speaker": "甲"},
                {"id": "R3", "statement": "封存值班记录。", "anchor_id": qc,
                 "delivery": "spoken", "speaker": "甲"},
            ],
        }],
        "replace_voice_picks": [
            {"requirement_id": "R1", "source_id": qb},
            {"requirement_id": "R2", "source_id": qb},
            {"requirement_id": "R3", "source_id": qc},
        ],
        "update_characters": [],
        "update_fatal_victims": [],
    }
    applied = pvr.apply_local_patch(
        baseline, patch,
        affected_fact_ids=scope["affected_fact_ids"],
        protected_fact_ids=scope["protected_fact_ids"],
        protected_req_ids=scope["protected_req_ids"],
    )
    clone = applied["stage1"]
    facts = {f["id"]: f for f in clone["facts"]}
    assert facts["F1"] == baseline["facts"][0]
    assert [q["id"] for q in facts["F2"]["requirements"]] == ["R4", "R2", "R3"]
    assert any(
        n["action"] == "renumber_requirement_id" and n["from"] == "R1" and n["to"] == "R4"
        for n in applied["normalizations"]
    )
    assert clone["voice_picks"][0] == {"requirement_id": "R1", "source_id": qa}
    new_picks = clone["voice_picks"][1:]
    assert [p["requirement_id"] for p in new_picks] == ["R4", "R2", "R3"]
    assert new_picks[0] == {"requirement_id": "R4", "source_id": qb}
    assert [p["requirement_id"] for p in clone["voice_picks"]].count("R1") == 1
    prepared = route.prepare(clone, novel, menu, CAP, BUDGET)
    assert prepared.lock.total_sec > 0


# ---------------------------------------------------------------------------
# Reviewer fix round counterexamples (P0-1 / P0-2 / P1-1 / P1-3 / P2-1)
# ---------------------------------------------------------------------------

def _full_stage1_from_fixed_patch(fixture):
    base = copy.deepcopy(fixture["baseline"])
    patch = _fixed_patch(fixture)
    return {
        "characters": list(base["characters"]),
        "events": copy.deepcopy(base["events"]),
        "fatal_victims": [],
        "facts": [copy.deepcopy(patch["replace_facts"][0])],
        "voice_picks": copy.deepcopy(patch["replace_voice_picks"]),
    }


def test_p0_1_local_round_full_stage1_deleting_protected_facts_rejected(chat_env):
    fixture = _local_revision_fixture()
    baseline = fixture["baseline"]
    bad_full = _full_stage1_from_fixed_patch(fixture)
    svc = _Svc([baseline, bad_full, None])
    res = lw.generate_lightweight_outline_result(
        fixture["novel"], service=svc, budget_max=BUDGET,
    )
    assert res["executable"] is False
    assert res["failure"]["code"] == "stage1_lock_invalid"
    codes = set(res["acceptance"]["codes"])
    assert "local_revision_protected_mutated" in codes
    assert "voice_unrepresentable" in codes


def test_p0_1_local_round_full_stage1_mutating_protected_fact_rejected(chat_env):
    fixture = _local_revision_fixture()
    baseline = fixture["baseline"]
    mutated = copy.deepcopy(baseline)
    mutated["facts"][0]["claim"] = "被篡改的墙上挂钟描述。"
    svc = _Svc([baseline, mutated, None])
    res = lw.generate_lightweight_outline_result(
        fixture["novel"], service=svc, budget_max=BUDGET,
    )
    assert res["executable"] is False
    assert res["failure"]["code"] == "stage1_lock_invalid"
    assert "local_revision_protected_mutated" in res["acceptance"]["codes"]


def test_p0_1_local_round_full_stage1_without_progress_rejected(chat_env):
    fixture = _local_revision_fixture()
    baseline = fixture["baseline"]
    svc = _Svc([baseline, copy.deepcopy(baseline), None])
    res = lw.generate_lightweight_outline_result(
        fixture["novel"], service=svc, budget_max=BUDGET,
    )
    assert res["executable"] is False
    assert res["failure"]["code"] == "stage1_lock_invalid"
    codes = set(res["acceptance"]["codes"])
    assert "local_revision_no_progress" in codes
    assert "voice_unrepresentable" in codes


def test_p0_1_full_stage1_guard_blocks_unauthorized_event_reorder():
    fixture = _local_revision_fixture()
    baseline = copy.deepcopy(fixture["baseline"])
    baseline["events"].append({"id": "E2", "summary": "学徒整理取表名单。", "kind": "推进"})
    baseline["facts"][-1]["event_id"] = "E2"
    reordered = copy.deepcopy(baseline)
    reordered["events"] = list(reversed(reordered["events"]))
    kwargs = dict(
        affected_fact_ids=["F3"],
        protected_fact_ids=["F1", "F2", "F4", "F5"],
        protected_req_ids=["R1", "R2", "R5", "R6"],
    )
    with pytest.raises(pvr.LocalRevisionError) as exc_info:
        pvr.guard_full_stage1_answer(baseline, reordered, **kwargs)
    assert exc_info.value.code == "local_revision_out_of_scope"
    guarded = pvr.guard_full_stage1_answer(baseline, reordered, allow_reorder=True, **kwargs)
    assert [e["id"] for e in guarded["events"]] == ["E2", "E1"]


def test_p0_2_rejection_notice_does_not_expand_scope_or_break_local_mode():
    fixture = _local_revision_fixture()
    baseline = fixture["baseline"]
    blockers = _baseline_problems(fixture)
    assert pvr.can_use_local_revision(baseline, blockers) is True
    scope0 = pvr.localize_baseline_scope(baseline, blockers)
    assert scope0["affected_fact_ids"] == ["F3"]

    notice = pvr.enrich_problem(
        {
            "code": "local_revision_out_of_scope", "owner": "stage1",
            "path": "replace_facts[F1]",
            "reason": "事实 F1 属于受保护范围，禁止改写或删除",
            "stable_refs": {"fact_ids": ["F3"]},
        },
        baseline, menu=fixture["menu"], novel=fixture["novel"], cap=CAP,
    )
    combined = blockers + [notice]
    assert pvr.can_use_local_revision(baseline, combined) is True
    scope1 = pvr.localize_baseline_scope(baseline, combined)
    assert scope1["affected_fact_ids"] == ["F3"]
    assert scope1["protected_fact_ids"] == ["F1", "F2", "F4", "F5"]

    fmt_notice = pvr.enrich_problem(
        {
            "code": "stage1_response_not_json", "owner": "stage1", "path": "",
            "reason": "Stage 1 回答不是可解析的 JSON 对象",
        },
        baseline, menu=fixture["menu"], novel=fixture["novel"], cap=CAP,
    )
    assert pvr.can_use_local_revision(baseline, blockers + [fmt_notice]) is True
    scope2 = pvr.localize_baseline_scope(baseline, blockers + [fmt_notice])
    assert scope2["affected_fact_ids"] == ["F3"]


def test_p0_2_extract_stable_refs_no_reason_bleed_or_event_spread():
    fixture = _local_revision_fixture()
    baseline = fixture["baseline"]
    problem = pvr.enrich_problem(
        {
            "code": "invalid_speaker", "owner": "stage1", "path": "R2",
            "reason": "事件 E1 中 R2 说话人错误，并提及 F1 与 F4",
        },
        baseline, menu=fixture["menu"], novel=fixture["novel"], cap=CAP,
    )
    refs = problem["stable_refs"]
    assert refs["fact_ids"] == ["F2"]
    assert refs["requirement_ids"] == ["R2"]
    assert refs["event_ids"] == []

    explicit = pvr.enrich_problem(
        {
            "code": "speaker_attribution_error", "owner": "stage1", "path": "",
            "reason": "F1 与 E1 的 R1 问题",
            "stable_refs": {"fact_ids": ["F3"], "requirement_ids": ["R3"]},
        },
        baseline, menu=fixture["menu"], novel=fixture["novel"], cap=CAP,
    )
    assert explicit["stable_refs"]["fact_ids"] == ["F3"]
    assert explicit["target_refs"]["requirement_ids"] == ["R3"]
    assert explicit["stable_refs"]["requirement_ids"] == ["R3"]
    assert "R4" in explicit["dependencies"]["sibling_req_ids"]
    assert "R1" not in explicit["stable_refs"]["requirement_ids"]
    r4_problem = pvr.enrich_problem(
        {
            "code": "speaker_attribution_error", "owner": "stage1", "path": "",
            "reason": "F3 的 R4 问题",
            "stable_refs": {"fact_ids": ["F3"], "requirement_ids": ["R4"]},
        },
        baseline, menu=fixture["menu"], novel=fixture["novel"], cap=CAP,
    )
    assert pvr.canonical_ref_key(explicit) != pvr.canonical_ref_key(r4_problem)

    order_problem = pvr.enrich_problem(
        {
            "code": "stage1_voice_event_order_conflict", "owner": "stage1",
            "path": "V2", "reason": "事件 E1 与 E2 顺序冲突",
        },
        baseline,
    )
    assert order_problem["category"] == "order_feasibility"
    assert {"F1", "F2", "F3", "F4", "F5"} <= set(order_problem["stable_refs"]["fact_ids"])


def test_p1_1_second_enrichment_fills_protected_scale_and_stage2_ops(chat_env):
    fixture = _local_revision_fixture()
    baseline = fixture["baseline"]
    raw = lpt._problem("speaker_attribution_error", "R2", "事件 E1 中 R2 说话人错误")
    [enriched] = lpt._enrich_problems(
        [raw], baseline, menu=fixture["menu"], novel=fixture["novel"], cap=CAP,
    )
    assert enriched["stable_refs"]["fact_ids"] == ["F2"]
    assert "F1" in enriched["protected_deps"]["protected_fact_ids"]
    assert "F2" not in enriched["protected_deps"]["protected_fact_ids"]
    assert enriched["protected_deps"]["protected_req_ids"]
    assert enriched["scale_delta"]["baseline_facts"] == 5
    assert enriched["scale_delta"]["baseline_reqs"] == 6
    assert enriched["scale_delta"]["baseline_voice_sec"] > 0
    assert enriched["scale_delta"]["affected_facts"] == 1

    stage2_raw = lpt._problem(
        "voice_binding_order", "shot_beats[0].voice_id", "声音顺序错误", owner="stage2",
    )
    [stage2_problem] = lpt._enrich_problems(
        [stage2_raw], baseline, menu=fixture["menu"], novel=fixture["novel"], cap=CAP,
    )
    assert stage2_problem["owner"] == "stage2"
    ops = stage2_problem["legal_actions"]["allowed_ops"]
    assert ops and "replace_affected_facts" not in ops
    feedback = lpt._feedback_block(
        [stage2_problem], stage1=False, draft=None, voice_route=True,
    )
    assert "replace_affected_facts" not in feedback

    novel, stage1, _stage2 = _dense_voice_fixture()
    _, menu = lpt._source_menu(novel, CAP)
    prepared = route.prepare(stage1, novel, menu, CAP, BUDGET)
    beats = _build_voice_stage2(prepared, menu)
    beats["shot_beats"][0]["voice_id"] = "V999"
    with pytest.raises(route.PickErrors) as exc_info:
        route.bind(beats, prepared, menu, novel)
    problems = exc_info.value.problems
    assert problems
    assert all(p["owner"] == "stage2" for p in problems)
    assert all("replace_affected_facts" not in p["legal_actions"]["allowed_ops"] for p in problems)
    assert all(
        {"stable_refs", "legal_actions", "protected_deps", "scale_delta", "reverify_requires"} <= p.keys()
        for p in problems
    )


def test_p1_3_duplicate_requirement_ids_in_patch_rejected():
    fixture = _local_revision_fixture()
    baseline = fixture["baseline"]
    problems = _baseline_problems(fixture)
    scope = pvr.localize_baseline_scope(baseline, problems)
    patch = _fixed_patch(fixture)
    patch["replace_facts"][0]["requirements"][1]["id"] = "R3"
    patch["replace_voice_picks"][1]["requirement_id"] = "R3"
    with pytest.raises(pvr.LocalRevisionError) as exc_info:
        pvr.apply_local_patch(
            baseline, patch,
            affected_fact_ids=scope["affected_fact_ids"],
            protected_fact_ids=scope["protected_fact_ids"],
            protected_req_ids=scope["protected_req_ids"],
        )
    assert exc_info.value.code == "local_revision_patch_invalid"


def _route_capacity_payload(k_counts):
    events, facts, picks, beats, novel_parts = [], [], [], [], []
    line_map = []
    for i in range(1, 6):
        ev, fid, rid = f"E{i}", f"F{i}", f"R{i}"
        events.append({"id": ev, "summary": f"第{i}组巡检交接。", "kind": "推进"})
        line = f"甲逐项核对第{i}组观测记录并确认交接完毕。"
        novel_parts.append(f"甲说道：“{line}”")
        line_map.append((ev, fid, rid, line))
    novel = "\r\n".join(novel_parts)
    _, menu = lpt._source_menu(novel, CAP)
    for i, (ev, fid, rid, line) in enumerate(line_map, 1):
        ref = _ref_of(novel, menu, line)
        facts.append({
            "id": fid, "event_id": ev, "claim": f"甲确认第{i}组记录交接完毕。",
            "source_ids": [ref],
            "requirements": [{
                "id": rid, "statement": f"确认第{i}组交接到位。", "anchor_id": ref,
                "delivery": "spoken", "speaker": "甲",
            }],
        })
        picks.append({"requirement_id": rid, "source_id": ref})
        beats.append({
            "event_id": ev, "text": f"甲在观测站确认第{i}组记录。", "purpose": "确认交接",
            "source_id": ref, "voice_id": f"V{i}", "visual_ids": [], "fatal_victims": [],
        })
        for _ in range(k_counts[i - 1]):
            beats.append({
                "event_id": ev, "text": f"甲查看第{i}组现场设备。", "purpose": "补充现场画面",
                "source_id": ref, "voice_id": "", "visual_ids": [], "fatal_victims": [],
            })
    stage1 = {
        "characters": ["甲"], "events": events, "fatal_victims": [],
        "facts": facts, "voice_picks": picks,
    }
    stage2 = {
        "unsupported_fact_ids": [], "shot_beats": beats,
        "end_hook": "", "hook_voice_ids": [],
    }
    return novel, stage1, stage2


def test_c2_1_route_a_tier2_stage2_overflow_blocked_then_trimmed_passes(chat_env):
    novel, stage1, heavy = _route_capacity_payload([44, 44, 44, 44, 44])
    svc = _Svc([stage1, heavy, heavy])
    res = lw.generate_lightweight_outline_result(novel, service=svc, budget_max=BUDGET)
    assert res["executable"] is False
    assert res["failure"]["code"] == "stage2_fill_invalid"
    capacity = [p for p in res["acceptance"]["problems"] if p.get("code") == "stage2_episode_capacity_overflow"]
    assert capacity, res["acceptance"]["problems"]
    problem = capacity[0]
    assert problem["owner"] == "stage2" and problem["category"] == "episode_capacity"
    assert problem["evidence"]["episode_count"] == 5 > problem["evidence"]["max_count"]
    assert problem["evidence"]["minimal_bins"] <= problem["evidence"]["max_count"]
    ops = problem["legal_actions"]["allowed_ops"]
    assert "reduce_redundant_silent_beats" in ops and "replace_affected_facts" not in ops
    diag = res["revision"]["episode_capacity"]
    assert diag["owner"] == "stage2" and diag["voice_only_bins"] <= chat_env["max_count"]

    trimmed_novel, trimmed_stage1, trimmed_stage2 = _route_capacity_payload([24, 24, 24, 24, 8])
    svc2 = _Svc([trimmed_stage1, trimmed_stage2])
    res2 = lw.generate_lightweight_outline_result(trimmed_novel, service=svc2, budget_max=BUDGET)
    assert res2["executable"] is True, res2.get("failure")
    schedule = es.plan_episodes(trimmed_novel, res2["plan"])
    assert schedule["episode_count"] == 4 <= chat_env["max_count"]
    assert all(ep["est_sec"] <= chat_env["hard_max_sec"] for ep in schedule["episodes"])


def _route_tier3_payload():
    events, facts, picks, beats, novel_parts = [], [], [], [], []
    rows = []
    for i in range(1, 6):
        ev = f"E{i}"
        events.append({"id": ev, "summary": f"第{i}组海图潮汐核对完成。", "kind": "推进"})
        for j in range(1, 11):
            line = f"值班员核对第{i:02d}组第{j:02d}项潮汐记录并逐项确认交接结果以及现场仪器读数无误"
            novel_parts.append(f"值班员说道：“{line}”")
            rows.append((ev, i, j, line))
    novel = "\r\n".join(novel_parts)
    _, menu = lpt._source_menu(novel, CAP)
    beat_no = 0
    for idx, (ev, i, j, line) in enumerate(rows, 1):
        ref = _ref_of(novel, menu, line)
        fid, rid = f"F{idx}", f"R{idx}"
        facts.append({
            "id": fid, "event_id": ev, "claim": f"值班员确认{i}-{j}项潮汐记录并交接无误。",
            "source_ids": [ref],
            "requirements": [{
                "id": rid, "statement": f"确认{i}-{j}项记录并交接。", "anchor_id": ref,
                "delivery": "spoken", "speaker": "值班员",
            }],
        })
        picks.append({"requirement_id": rid, "source_id": ref})
        beat_no += 1
        beats.append({
            "event_id": ev, "text": f"值班员核对第{i}组第{j}项记录。", "purpose": "核对记录",
            "source_id": ref, "voice_id": f"V{beat_no}", "visual_ids": [], "fatal_victims": [],
        })
    stage1 = {
        "characters": ["值班员"], "events": events, "fatal_victims": [],
        "facts": facts, "voice_picks": picks,
    }
    stage2 = {
        "unsupported_fact_ids": [], "shot_beats": beats,
        "end_hook": "", "hook_voice_ids": [],
    }
    return novel, stage1, stage2


def test_c2_1_route_a_tier3_stage1_pressure_minimal_prefix_stable_refs(chat_env, monkeypatch):
    monkeypatch.setenv("EPISODE_TARGET_COMFORT_SEC", "120")
    monkeypatch.setenv("EPISODE_HARD_MAX_SEC", "140")
    monkeypatch.setenv("EPISODE_MAX_COUNT", "3")
    chat_env = es.episode_split_settings()
    novel, stage1, stage2 = _route_tier3_payload()
    svc = _Svc([stage1, stage2])
    res = lw.generate_lightweight_outline_result(novel, service=svc, budget_max=BUDGET)
    assert res["executable"] is False
    assert res["failure"]["code"] == "stage2_fill_invalid"
    capacity = [p for p in res["acceptance"]["problems"] if p.get("code") == "stage1_episode_capacity_overflow"]
    assert capacity, res["acceptance"]["problems"]
    problem = capacity[0]
    assert problem["owner"] == "stage1" and problem["category"] == "episode_capacity"
    diag = res["revision"]["episode_capacity"]
    assert diag["owner"] == "stage1" and diag["minimal_bins"] > chat_env["max_count"]
    assert diag["required_reduction_sec"] > 0
    assert problem["evidence"]["required_reduction_sec"] > 0
    assert problem["evidence"]["pressure_events"]
    assert len(problem["evidence"]["pressure_events"]) >= 2
    assert len(problem["stable_refs"]["fact_ids"]) == 10 < len(stage1["facts"])
    assert problem["stable_refs"]["event_ids"] == ["E1"]
    assert set(problem["stable_refs"]["requirement_ids"]) == {f"R{i}" for i in range(1, 11)}
    assert problem["protected_deps"]["protected_fact_ids"]
    assert problem["scale_delta"]["baseline_facts"] == 50
    assert problem["scale_delta"]["baseline_voice_sec"] > 0
    assert problem["legal_actions"]["resplit_required"] is True
    assert "delete_obligations" not in problem["legal_actions"]["allowed_ops"]


# ---------------------------------------------------------------------------
# Second review round counterexamples (P1-1 / P1-2 / P2-1) via production entry
# ---------------------------------------------------------------------------

def test_p1_1_production_entry_stage2_bind_failure_carries_protected_and_scale(chat_env):
    novel, stage1, stage2 = _dense_voice_fixture()
    bad_stage2 = copy.deepcopy(stage2)
    bad_stage2["shot_beats"][0]["voice_id"] = "V999"
    svc = _Svc([stage1, bad_stage2, copy.deepcopy(bad_stage2)])
    res = lw.generate_lightweight_outline_result(novel, service=svc, budget_max=BUDGET)
    assert res["executable"] is False
    assert res["failure"]["code"] == "stage2_fill_invalid"
    problems = res["acceptance"]["problems"]
    bind_probs = [p for p in problems if p.get("code") == "voice_binding_invalid"]
    assert bind_probs, problems
    for problem in bind_probs:
        assert problem["owner"] == "stage2"
        assert problem["protected_deps"]["protected_fact_ids"]
        assert problem["scale_delta"]["baseline_facts"] > 0
        assert problem["scale_delta"]["baseline_voice_sec"] > 0


def test_p1_2_production_entry_stage2_schema_error_allows_only_stage2_op(chat_env):
    novel, stage1, _stage2 = _dense_voice_fixture()
    bad = {
        "unsupported_fact_ids": [], "shot_beats": "not_a_list",
        "end_hook": "", "hook_voice_ids": [],
    }
    svc = _Svc([stage1, copy.deepcopy(bad), copy.deepcopy(bad)])
    res = lw.generate_lightweight_outline_result(novel, service=svc, budget_max=BUDGET)
    assert res["executable"] is False
    assert res["failure"]["code"] == "stage2_fill_invalid"
    problems = res["acceptance"]["problems"]
    schema_probs = [p for p in problems if p.get("code") == "voice_contract_array"]
    assert schema_probs, problems
    for problem in schema_probs:
        assert problem["owner"] == "stage2"
        assert problem["legal_actions"]["allowed_ops"] == ["regenerate_stage2_response"]
        assert "resubmit_stage1_response" not in problem["legal_actions"]["allowed_ops"]
        assert "replace_affected_facts" not in problem["legal_actions"]["allowed_ops"]


def test_p2_1_local_rejection_notice_protects_attacked_fact(chat_env):
    fixture = _local_revision_fixture()
    baseline = fixture["baseline"]
    bad_scope = _fixed_patch(fixture)
    bad_scope["replace_facts"].append(copy.deepcopy(baseline["facts"][0]))
    svc = _Svc([baseline, bad_scope])
    res = lw.generate_lightweight_outline_result(
        fixture["novel"], service=svc, budget_max=BUDGET,
    )
    assert res["executable"] is False
    assert res["failure"]["code"] == "stage1_lock_invalid"
    problems = res["acceptance"]["problems"]
    rejected = [p for p in problems if p.get("code") == "local_revision_out_of_scope"]
    assert rejected, problems
    notice = rejected[0]
    assert "F1" in notice["protected_deps"]["protected_fact_ids"]
    assert "F1" not in notice["stable_refs"]["fact_ids"]
    assert notice["stable_refs"]["fact_ids"] == ["F3"]


@pytest.mark.parametrize("voice_route,heavy", [(False, True), (True, True), (False, False), (True, False)])
def test_wp3_previous_false_capacity_failure_recovers_actual_admitted_episodes(
    chat_env, monkeypatch, voice_route, heavy,
):
    """Old event-only negatives become verified positives, not weakened gates."""
    monkeypatch.setenv(route.ENV, "1" if voice_route else "0")
    if heavy:
        factory = _route_capacity_payload if voice_route else _capacity_payload
        novel, stage1, stage2 = factory([34] * 5)
    else:
        factory = _route_tier3_payload if voice_route else _tier3_payload
        novel, stage1, stage2 = factory()
    res = lw.generate_lightweight_outline_result(
        novel, service=_Svc([stage1, stage2]), budget_max=BUDGET,
    )
    assert res["executable"] is True, res.get("failure")
    schedule, subplans = episodes.prepare_episodes(
        res["plan"], novel, {"book_index": 1, "book_name": "匿名观测卷", "chapter_index": 1}, "",
    )
    assert schedule["split_reason"] == "event_internal_beat_repack"
    assert 1 <= len(subplans) == schedule["episode_count"] <= chat_env["max_count"]
    assert sum(ep["beat_count"] for ep in schedule["episodes"]) == len(stage2["shot_beats"])
    assert sum(ep["dialogue_count"] for ep in schedule["episodes"]) == (5 if heavy else 50)
    for ep, sub in zip(schedule["episodes"], subplans):
        assert ep["est_sec"] <= chat_env["hard_max_sec"]
        assert ep["dialogue_count"] > 0
        assert production.admit_production_plan(sub, novel)["admitted"] is True
