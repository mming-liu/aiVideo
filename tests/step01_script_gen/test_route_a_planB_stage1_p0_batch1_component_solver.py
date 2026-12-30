"""Stage1 P0 Batch 1: deterministic unified preflight & component-level solver.

Zero real model calls.  All regression cases use anonymous cross-novel
constructions testing the exact mechanisms from the two Ch01 trials.
"""
from __future__ import annotations

import copy
import pytest

from step01_script_gen import lightweight_plan_two_stage as lpt
from step01_script_gen import plan_voice_revision as pvr
from step01_script_gen import plan_voice_route as route

pytestmark = pytest.mark.v2_request

CAP = 15.0
BUDGET = 680.0
PLANB_ENV = "STEP01_ROUTE_A_PLANB_CROSS_SHOT"


@pytest.fixture(autouse=True)
def _enable_planb(monkeypatch):
    monkeypatch.setenv(PLANB_ENV, "1")


def test_b1_order_conflict_identity_ignores_volatile_v_numbers():
    """Same obligation/event/span inversion under V26/V24 vs V31/V29 shares one signature."""
    base_prob = {
        "code": "stage1_voice_event_order_conflict",
        "path": "V26",
        "reason": "声音顺序与事件顺序冲突：V26（事件 E9 位置 8，义务 R46，原文 [3503:3556]）晚于原文更靠前的 V24（事件 E12 位置 11，义务 R56，原文 [3448:3503]）",
        "target_refs": {"requirement_ids": ["R46", "R56"]},
        "evidence": {
            "requirement_ids": ["R46", "R56"],
            "order_relation": "E9[3503:3556]<E12[3448:3503]",
        },
    }
    cand_prob = {
        "code": "stage1_voice_event_order_conflict",
        "path": "V31",
        "reason": "声音顺序与事件顺序冲突：V31（事件 E9 位置 8，义务 R46，原文 [3503:3556]）晚于原文更靠前的 V29（事件 E12 位置 11，义务 R56，原文 [3448:3503]）",
        "target_refs": {"requirement_ids": ["R46", "R56"]},
        "evidence": {
            "requirement_ids": ["R46", "R56"],
            "order_relation": "E9[3503:3556]<E12[3448:3503]",
        },
    }
    diff_relation_prob = {
        **cand_prob,
        "evidence": {
            "requirement_ids": ["R46", "R56"],
            "order_relation": "E9[3600:3650]<E12[3448:3503]",
        },
    }
    assert pvr.problem_signature(base_prob) == pvr.problem_signature(cand_prob)
    assert "V26" not in pvr.canonical_ref_key(base_prob)
    assert "V31" not in pvr.canonical_ref_key(cand_prob)
    assert "order_relation=E9[3503:3556]<E12[3448:3503]" in pvr.canonical_ref_key(base_prob)
    assert pvr.problem_signature(base_prob) != pvr.problem_signature(diff_relation_prob)

    # Adoption decision treats V26->V31 shift as preexisting, not newly_introduced/unproven
    other_fixed = {
        "code": "invalid_speaker",
        "path": "R1",
        "reason": "说话人不在名册",
        "target_refs": {"requirement_ids": ["R1"]},
    }
    dec = pvr.adoption_decision(
        [other_fixed, base_prob],
        [cand_prob],
        baseline_coverage={"checked_phases": ["facts", "picks", "timing", "post_order_partial"]},
    )
    assert dec["adopt"] is True
    assert dec["resolved_count"] == 1
    assert len(dec["attribution"]["preexisting"]) == 1
    assert dec["attribution"]["newly_introduced"] == []
    assert dec["attribution"]["unproven"] == []


def test_b1_component_graph_connects_cross_fact_overlap_comma_and_occupancy():
    """Components connect beyond same @ parent: cross-fact overlap, comma-adjacent, occupancy."""
    novel = (
        "林远清清晨起身，整理行囊，顺手带走铜牌。"
        "阿衡在院门外低声说：“别忘了带走铜牌。”"
        "老仆站在廊下点了点头。"
    )
    _, menu = lpt._source_menu(novel, CAP)
    refs = sorted(menu.keys(), key=lambda r: menu[r])
    comma_idx = novel.index("，")
    comma_idx2 = novel.index("，", comma_idx + 1)
    end_s1 = novel.index("。") + 1
    custom_menu = {
        "@1.1": (0, comma_idx),
        "@1.2": (comma_idx + 1, comma_idx2),
        "@2": (end_s1, novel.index("。”") + 2),
        "@3": (novel.index("老仆"), len(novel)),
    }
    data = {
        "characters": ["林远清", "阿衡", "老仆"],
        "events": [
            {"id": "E1", "kind": "main", "summary": "起身出发"},
            {"id": "E2", "kind": "main", "summary": "院门叮嘱"},
            {"id": "E3", "kind": "main", "summary": "廊下目送"},
        ],
        "fatal_victims": [],
        "facts": [
            {
                "id": "F1", "event_id": "E1", "claim": "起身整理",
                "source_ids": ["@1.1"],
                "requirements": [
                    {"id": "R1", "statement": "林远清清晨起身", "delivery": "narration", "speaker": "", "source_id": "@1.1", "anchor_id": "@1.1"},
                ],
            },
            {
                "id": "F2", "event_id": "E2", "claim": "整理行囊",
                "source_ids": ["@1.2"],
                "requirements": [
                    {"id": "R2", "statement": "整理行囊", "delivery": "narration", "speaker": "", "source_id": "@1.2", "anchor_id": "@1.2"},
                ],
            },
            {
                "id": "F3", "event_id": "E3", "claim": "老仆目送",
                "source_ids": ["@3"],
                "requirements": [
                    {"id": "R3", "statement": "老仆站在廊下点头", "delivery": "narration", "speaker": "", "source_id": "@3", "anchor_id": "@3"},
                ],
            },
        ],
    }
    comps = route.build_selection_components(data, custom_menu, novel, CAP)
    comp_r1 = next(c for c in comps if "R1" in c["requirement_ids"])
    assert set(comp_r1["requirement_ids"]) == {"R1", "R2"}
    assert set(comp_r1["fact_ids"]) == {"F1", "F2"}
    assert set(comp_r1["event_ids"]) == {"E1", "E2"}
    edge_reasons = set(comp_r1["edges"][0]["reasons"])
    assert "comma_adjacent" in edge_reasons
    assert "incompatible_merge" in edge_reasons
    comp_r3 = next(c for c in comps if "R3" in c["requirement_ids"])
    assert comp_r3["requirement_ids"] == ["R3"]


def test_b1_unified_preflight_reports_all_provable_issues_and_keeps_missing_unchecked():
    """Unified preflight surfaces roster, conflict, timing, order at once; missing stays unchecked."""
    long_clause = (
        "周明哲自幼苦读诗书十余载，平日里遍访名师研习经义策论，每逢州府大比皆名列前茅，"
        "乡邻无不称赞其才学渊博气度沉稳，连郡守大人也曾亲笔题字嘉勉他日后必成大器，"
        "只是如今家道中落田产尽失，仍不得不亲自操持柴米油盐与账目往来，昼夜操劳不敢稍懈。"
    )
    novel = (
        "第一段：林远清先在书房整理旧账。"
        "第二段：阿衡在院中说：“此事不可外传。”"
        f"第三段：{long_clause}"
        "第四段：老仆在门外低声应道：“老奴记下了。”"
    )
    _, menu = lpt._source_menu(novel, CAP)
    r_s1 = next(k for k, (s, e) in menu.items() if "林远清先在书房" in novel[s:e])
    r_s2 = next(k for k, (s, e) in menu.items() if "此事不可外传" in novel[s:e])
    r_s3 = next(k for k, (s, e) in menu.items() if "周明哲自幼苦读" in novel[s:e])
    r_s4 = next(k for k, (s, e) in menu.items() if "老奴记下了" in novel[s:e])

    data = {
        "characters": ["林远清", "阿衡"],
        "events": [
            {"id": "E1", "kind": "main", "summary": "院中叮嘱"},
            {"id": "E2", "kind": "main", "summary": "书房理账"},
            {"id": "E3", "kind": "main", "summary": "长段背景"},
        ],
        "fatal_victims": [],
        "facts": [
            {
                "id": "F1", "event_id": "E2", "claim": "书房整理",
                "source_ids": [r_s1],
                "requirements": [
                    {"id": "R1", "statement": "林远清先在书房整理旧账", "delivery": "narration", "speaker": "", "source_id": r_s1, "anchor_id": r_s1},
                ],
            },
            {
                "id": "F2", "event_id": "E1", "claim": "院中叮嘱",
                "source_ids": [r_s2],
                "requirements": [
                    {"id": "R2", "statement": "阿衡叮嘱不可外传", "delivery": "spoken", "speaker": "阿衡", "source_id": r_s2, "anchor_id": r_s2},
                ],
            },
            {
                "id": "F3", "event_id": "E3", "claim": "长段背景与应答",
                "source_ids": [r_s3, r_s4],
                "requirements": [
                    {"id": "R3", "statement": "周明哲家道中落仍操劳", "delivery": "narration", "speaker": "", "source_id": r_s3, "anchor_id": r_s3},
                    {"id": "R4", "statement": "老仆应答记下", "delivery": "spoken", "speaker": "老仆", "source_id": r_s4, "anchor_id": r_s4},
                ],
            },
        ],
    }
    pf = route.preflight_stage1(data, novel, menu, CAP, BUDGET)
    codes = {p["code"] for p in pf["problems"]}
    assert "invalid_speaker" in codes
    assert "stage1_voice_event_order_conflict" in codes
    assert "voice_unrepresentable" in codes
    assert "R3" in pf["unchecked_req_ids"]
    assert "post_order_partial" in pf["checked_phases"]
    assert "post_order" not in pf["checked_phases"]
    assert len(pf["components"]) >= 1


def test_b1_incomplete_candidates_never_recommended_and_budget_vs_infeasible_separated():
    """@25/@44 mechanism: mechanical>0 & complete==0 -> incomplete_candidates_only, recommended=[].
    Also proves search_budget_exhausted != proven_infeasible."""
    seg_a = "陆承安守孝三年期满之后，独自接手家中全部盐号与漕运产业，日夜核查账簿不敢有丝毫懈怠，"
    seg_mid = "一时成了江南府城最炙手可热的未婚才俊，"
    seg_b = "各路官宦世家与富商巨贾纷纷托人上门说亲，短短半月间府门前的青石台阶几乎被媒人踏平。"
    novel = seg_a + seg_mid + seg_b
    s_mid = len(seg_a)
    s_b = len(seg_a) + len(seg_mid)
    menu = {
        "@1": (0, len(novel)),
        "@1.1": (0, s_mid - 1),
        "@1.2": (s_b, len(novel)),
    }
    data = {
        "characters": ["陆承安"],
        "events": [{"id": "E1", "kind": "main", "summary": "接手家业"}],
        "fatal_victims": [],
        "facts": [
            {
                "id": "F1", "event_id": "E1", "claim": "接手家业且成为抢手未婚才俊",
                "source_ids": ["@1"],
                "requirements": [
                    {"id": "R1", "statement": "陆承安守孝期满接手家业", "delivery": "narration", "speaker": "", "source_id": "@1.1", "anchor_id": "@1.1"},
                    {"id": "R2", "statement": "各路世家托媒人上门踏平门槛", "delivery": "narration", "speaker": "", "source_id": "@1.2", "anchor_id": "@1.2"},
                ],
            },
        ],
    }
    comps = route.build_selection_components(data, menu, novel, CAP)
    assert len(comps) == 1
    res = route.solve_selection_component(
        comps[0], data, menu, novel, CAP,
        required_segments=["最炙手可热的未婚才俊"],
        max_states=1000,
    )
    assert res["mechanical_count"] >= 1
    assert res["complete_count"] == 0
    assert res["status"] == route.COMPONENT_STATUS_INCOMPLETE_CANDIDATES_ONLY
    assert res["recommended_solutions"] == []
    assert res["exhausted_budget"] is False

    res_budget = route.solve_selection_component(
        comps[0], data, menu, novel, CAP,
        required_segments=["最炙手可热的未婚才俊"],
        max_states=1,
    )
    assert res_budget["status"] == route.COMPONENT_STATUS_SEARCH_BUDGET_EXHAUSTED
    assert res_budget["exhausted_budget"] is True

    data_inf = copy.deepcopy(data)
    data_inf["events"].append({"id": "E2", "kind": "main", "summary": "另一事件"})
    data_inf["facts"].append({
        "id": "F2", "event_id": "E2", "claim": "冲突事件",
        "source_ids": ["@1.1"],
        "requirements": [
            {"id": "R3", "statement": "另一事件占用同一段", "delivery": "narration", "speaker": "", "source_id": "@1.1", "anchor_id": "@1.1"},
        ],
    })
    data_inf["facts"][0]["requirements"] = [data_inf["facts"][0]["requirements"][0]]
    comp_inf = route.build_selection_components(data_inf, {"@1.1": menu["@1.1"]}, novel, CAP)[0]
    res_inf = route.solve_selection_component(
        comp_inf, data_inf, {"@1.1": menu["@1.1"]}, novel, CAP,
        candidate_refs_by_req={"R1": ["@1.1"], "R3": ["@1.1"]},
        max_states=100,
    )
    assert res_inf["status"] == route.COMPONENT_STATUS_PROVEN_INFEASIBLE
    assert res_inf["exhausted_budget"] is False
    assert res_inf["mechanical_count"] == 0


def test_b1_anonymous_split_positive_case_passes_production_entry():
    """@32-class mechanism: explicit split into two legal non-merging sub-spans passes solver & prepare()."""
    part1 = "陆承安整日与几位知交好友游山玩水，城南城北四处浪荡毫无正形。"
    part2 = "骑马射猎饮酒听曲样样精通，不到一年便在坊间落下个纨绔浮浪的坏名声。"
    part3 = "老管家叹道：“少爷如今这名声可怎么收场？”"
    novel = part1 + part2 + part3
    q_start = novel.index("“") + 1
    q_end = novel.index("”")
    menu = {
        "@1": (0, len(part1) + len(part2)),
        "@1.1": (0, len(part1)),
        "@1.2": (len(part1), len(part1) + len(part2)),
        "@2": (q_start, q_end),
    }
    data = {
        "characters": ["陆承安", "老管家"],
        "events": [
            {"id": "E1", "kind": "main", "summary": "浪荡成名"},
            {"id": "E2", "kind": "main", "summary": "管家叹息"},
        ],
        "fatal_victims": [],
        "facts": [
            {
                "id": "F1", "event_id": "E1", "claim": "四处浪荡一年后落下坏名声",
                "source_ids": ["@1.1", "@1.2"],
                "requirements": [
                    {"id": "R1", "statement": "陆承安与知交好友到处浪荡", "delivery": "narration", "speaker": "", "source_id": "@1.1", "anchor_id": "@1.1"},
                    {"id": "R1_b", "statement": "骑马饮酒听曲样样精通", "delivery": "narration", "speaker": "", "source_id": "@1.2", "anchor_id": "@1.2"},
                    {"id": "R2", "statement": "不到一年落下纨绔浮浪坏名声", "delivery": "narration", "speaker": "", "source_id": "@1.2", "anchor_id": "@1.2"},
                ],
            },
            {
                "id": "F2", "event_id": "E2", "claim": "管家担忧名声",
                "source_ids": ["@2"],
                "requirements": [
                    {"id": "R3", "statement": "老管家叹息名声难以收场", "delivery": "spoken", "speaker": "老管家", "source_id": "@2", "anchor_id": "@2"},
                ],
            },
        ],
    }
    pf = route.preflight_stage1(
        data, novel, menu, CAP, BUDGET,
        required_segments_by_component={"@1": ["四处浪荡", "骑马射猎", "坏名声"]},
    )
    assert pf["problems"] == []
    comp_split = next(c for c in pf["components"] if "@1" in c["group_bases"])
    solver = comp_split["solver"]
    assert solver["status"] == route.COMPONENT_STATUS_FEASIBLE
    assert solver["complete_count"] >= 1
    assert len(solver["recommended_solutions"]) >= 1

    prepared = route.prepare(data, novel, menu, CAP, BUDGET)
    assert len(prepared.lock.units) == 3
    joined = "".join(u.text for u in prepared.lock.units)
    assert "四处浪荡" in joined and "骑马射猎" in joined and "坏名声" in joined


def test_b1_preflight_default_auto_derives_required_segments_and_reports_incomplete():
    """Default preflight_stage1 (no explicit required_segments_by_component) auto-derives
    uncovered clauses inside owning fact.source_ids and surfaces incomplete_candidates_only."""
    seg_a = "陆承安守孝三年期满之后，独自接手家中全部盐号与漕运产业，日夜核查账簿不敢有丝毫懈怠，"
    seg_mid = "一时成了江南府城最炙手可热的未婚才俊，"
    seg_b = "各路官宦世家与富商巨贾纷纷托人上门说亲，短短半月间府门前的青石台阶几乎被媒人踏平。"
    novel = seg_a + seg_mid + seg_b
    s_mid = len(seg_a)
    s_b = len(seg_a) + len(seg_mid)
    menu = {
        "@1": (0, len(novel)),
        "@1.1": (0, s_mid - 1),
        "@1.2": (s_b, len(novel)),
    }
    data = {
        "characters": ["陆承安"],
        "events": [{"id": "E1", "kind": "main", "summary": "接手家业"}],
        "fatal_victims": [],
        "facts": [
            {
                "id": "F1", "event_id": "E1", "claim": "接手家业且成为抢手未婚才俊",
                "source_ids": ["@1"],
                "requirements": [
                    {"id": "R1", "statement": "陆承安守孝期满接手家业", "delivery": "narration", "speaker": "", "source_id": "@1.1", "anchor_id": "@1.1"},
                    {"id": "R2", "statement": "各路世家托媒人上门踏平门槛", "delivery": "narration", "speaker": "", "source_id": "@1.2", "anchor_id": "@1.2"},
                ],
            },
        ],
    }
    pf = route.preflight_stage1(data, novel, menu, CAP, BUDGET)
    assert len(pf["components"]) == 1
    solver = pf["components"][0]["solver"]
    assert solver["mechanical_count"] >= 1
    assert solver["complete_count"] == 0
    assert solver["status"] == route.COMPONENT_STATUS_INCOMPLETE_CANDIDATES_ONLY
    assert solver["recommended_solutions"] == []
    summary = pf["coverage"]["component_summary"]
    assert summary["total"] == 1
    assert summary["total_components"] == 1
    assert summary["skipped_components"] == 0
    assert summary["incomplete_candidates_only"] == 1
    assert summary["incomplete_component_ids"] == [pf["components"][0]["component_id"]]
    assert pf["component_summary"] == summary


def test_b1_dual_schedulers_invoke_preflight_stage1_and_surface_component_summary(monkeypatch):
    """Both Route A schedulers run lightweight per-candidate diagnostics and invoke
    preflight_stage1 only at the Stage-1 acceptance gate, surfacing component_summary.
    Rejected candidates must not trigger the expensive component-solve gate."""
    import copy
    import json
    from types import SimpleNamespace

    novel = "林远清低声说道：“明日启程。”"
    _, menu = lpt._source_menu(novel, CAP)
    ref_all = next(k for k, (s, e) in menu.items() if "林远清低声说道" in novel[s:e])
    ref_q = next(k for k, (s, e) in menu.items() if novel[s:e] == "明日启程。")
    good_stage1 = {
        "characters": ["林远清"],
        "events": [{"id": "E1", "kind": "main", "summary": "约定启程"}],
        "fatal_victims": [],
        "facts": [
            {
                "id": "F1", "event_id": "E1", "claim": "约定明日启程",
                "source_ids": [ref_all, ref_q],
                "requirements": [
                    {
                        "id": "R1", "statement": "林远清说明日启程",
                        "delivery": "spoken", "speaker": "林远清",
                        "source_id": ref_q, "anchor_id": ref_q,
                    },
                ],
            },
        ],
    }
    bad_stage1 = copy.deepcopy(good_stage1)
    bad_stage1["facts"][0]["requirements"][0]["speaker"] = "未知角色"

    calls = []
    real_preflight = route.preflight_stage1

    def _spy(*args, **kwargs):
        out = real_preflight(*args, **kwargs)
        calls.append(out)
        return out

    monkeypatch.setattr(route, "preflight_stage1", _spy)
    monkeypatch.setenv("LIGHTWEIGHT_PLAN_TWO_STAGE", "1")
    monkeypatch.setenv(route.ENV, "1")
    monkeypatch.setenv(PLANB_ENV, "1")
    monkeypatch.delenv(route.SEMANTIC_REVIEW_ENV, raising=False)
    monkeypatch.setattr("step01_script_gen.outline.round_archive_writer", lambda *a, **k: None)

    class _FakeService:
        def __init__(self, payload):
            self._payload = payload
            self.seq = 0

        def generate(self, req):
            self.seq += 1
            return SimpleNamespace(
                success=True,
                call_id="fake-%d" % self.seq,
                text=self._payload,
                error="",
            )

    runners = (
        lambda payload: lpt.run_two_stage_lightweight_plan(
            novel, service=_FakeService(payload), budget_max=BUDGET,
            semantic_reviewer=False,
        ),
        lambda payload: lpt._run_two_stage_legacy_plan(
            novel, service=_FakeService(payload), budget_max=BUDGET,
            semantic_reviewer=False,
        ),
    )
    good_payload = json.dumps(good_stage1, ensure_ascii=False)
    bad_payload = json.dumps(bad_stage1, ensure_ascii=False)
    for runner in runners:
        # 1. Stage-1 acceptance gate invokes preflight once and surfaces the summary.
        calls.clear()
        res = runner(good_payload)
        assert res["executable"] is False
        assert len(calls) == 1
        assert "component_summary" in calls[0]["coverage"]
        summary = res["revision"]["component_summary"]
        assert summary == calls[0]["component_summary"]
        assert summary["total_components"] >= 1
        assert summary["skipped_components"] == summary["total_components"] - summary["total"]

        # 2. Per-candidate diagnostics stay lightweight: rejected candidates
        #    never reach the component-solve gate.
        calls.clear()
        res_bad = runner(bad_payload)
        assert res_bad["executable"] is False
        assert calls == []


def test_b1_gate_preflight_cache_returns_isolated_copies():
    """In-place mutation of a gate result must not leak into a later cache hit."""
    cache = {}
    key = ("digest", 15.0, 680.0, ("林远清",), True)
    payload = {
        "prepared": None,
        "problems": [],
        "coverage": {
            "component_summary": {
                "total": 1, "total_components": 1, "skipped_components": 0,
                "incomplete_candidates_only": 0,
            },
        },
        "components": [
            {
                "component_id": "C1",
                "solver": {
                    "status": "feasible",
                    "recommended_solutions": [{"assignment": {"R1": "@1"}}],
                },
            },
        ],
        "component_summary": {
            "total": 1, "total_components": 1, "skipped_components": 0,
            "incomplete_candidates_only": 0,
        },
    }
    lpt._stage1_gate_cache_put(cache, key, payload)
    payload["component_summary"]["total"] = 77
    first = lpt._stage1_gate_cache_get(cache, key)
    assert first is not None
    assert first["component_summary"]["total"] == 1
    first["component_summary"]["total"] = 99
    first["coverage"]["component_summary"]["total"] = 99
    first["components"][0]["solver"]["recommended_solutions"][0]["assignment"]["R1"] = "@9"
    second = lpt._stage1_gate_cache_get(cache, key)
    assert second["component_summary"]["total"] == 1
    assert second["coverage"]["component_summary"]["total"] == 1
    assert (
        second["components"][0]["solver"]["recommended_solutions"][0]["assignment"]["R1"]
        == "@1"
    )
    assert lpt._stage1_gate_cache_get(cache, ("missing",)) is None


def test_b1_only_needed_reports_totals_and_ignores_protected_refs():
    """only_needed distinguishes partition size from solved count; protected ids
    must not drag unrelated components into the solve."""
    novel = "林远清清晨起身。老仆站在廊下点头。"
    first_end = novel.index("。") + 1
    menu = {"@1": (0, first_end), "@2": (first_end, len(novel))}
    data = {
        "characters": ["林远清", "老仆"],
        "events": [
            {"id": "E1", "kind": "main", "summary": "起身"},
            {"id": "E2", "kind": "main", "summary": "点头"},
        ],
        "fatal_victims": [],
        "facts": [
            {
                "id": "F1", "event_id": "E1", "claim": "林远清起身",
                "source_ids": ["@1"],
                "requirements": [{
                    "id": "R1", "statement": "林远清清晨起身",
                    "delivery": "narration", "speaker": "",
                    "source_id": "@1", "anchor_id": "@1",
                }],
            },
            {
                "id": "F2", "event_id": "E2", "claim": "老仆点头",
                "source_ids": ["@2"],
                "requirements": [{
                    "id": "R2", "statement": "老仆站在廊下点头",
                    "delivery": "narration", "speaker": "",
                    "source_id": "@2", "anchor_id": "@2",
                }],
            },
        ],
    }
    comps = route.build_selection_components(data, menu, novel, CAP)
    assert len(comps) == 2
    diag = {
        "prepared": None,
        "problems": [{
            "code": "voice_unrepresentable",
            "target_refs": {"requirement_ids": ["R1"]},
            "protected_fact_ids": ["F2"],
            "protected_event_ids": ["E2"],
            "evidence": {
                "requirement_ids": ["R1"],
                "protected_fact_ids": ["F2"],
                "protected_event_ids": ["E2"],
            },
        }],
        "coverage": {"unchecked_req_ids": []},
    }
    solved, summary = route._solve_preflight_components(
        data, novel, menu, CAP, diag, only_needed=True,
    )
    assert summary["total_components"] == 2
    assert summary["skipped_components"] == 1
    assert summary["total"] == 1
    assert sum(summary[k] for k in (
        route.COMPONENT_STATUS_FEASIBLE,
        route.COMPONENT_STATUS_INCOMPLETE_CANDIDATES_ONLY,
        route.COMPONENT_STATUS_PROVEN_INFEASIBLE,
        route.COMPONENT_STATUS_SEARCH_BUDGET_EXHAUSTED,
    )) == 1
    assert {rid for c in solved for rid in c["requirement_ids"]} == {"R1"}
