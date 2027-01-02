"""WP3 forward episode feasibility; all model calls disabled by test transport guard."""
from __future__ import annotations

import copy

from step01_v2 import episodes, production
from tests.step01_script_gen import test_route_a_planB_cross_shot as cross
from tests.step01_script_gen import test_route_a_v2_wp13_wp14_capacity_revision as capacity
from step01_script_gen import episode_split as es
from tests.step01_script_gen.test_episode_split import _make_outline_from_events
from tests.step01_script_gen.test_route_a_planB_stage1_wp2_obligation_fidelity import (
    _load_fixture, _menu,
)
from step01_script_gen import plan_voice_route as route
import pytest


def test_wp3_stage1_pressure_is_not_episode_acceptance(monkeypatch):
    cfg = {"hard_max_sec": 15, "target_comfort_sec": 12, "min_sec": 3, "max_count": 4}
    monkeypatch.setattr("shared.config.episode_split_enabled", lambda: True)
    monkeypatch.setattr("shared.config.episode_split_settings", lambda: cfg)
    chapter = _load_fixture()["minimal_18s"]
    novel = chapter["novel_text"]
    result = route.diagnose_stage1(chapter["stage1_base"], novel, _menu(novel), 15, 18)
    assert result["problems"]
    pressure = result["episode_pressure"]
    assert result["coverage"]["episode_pressure"] == pressure
    assert pressure["stage2_layout_known"] is False
    assert pressure["hard_reject"] is False
    assert pressure["visual_cost_sec"] is None
    assert not pressure["complete_voice_evidence"]


def test_wp3_voice_only_dialogue_pressure_and_exact_windows():
    metric = {"complete_obligations": True, "failed_groups": [], "units": [
        {"event_id": "E1", "delivery": "narration", "duration_sec": 8},
        {"event_id": "E2", "delivery": "narration", "duration_sec": 8},
        {"event_id": "E2", "delivery": "spoken", "duration_sec": 4, "cross_shot": True},
        {"event_id": "E3", "delivery": "spoken", "duration_sec": 4},
    ]}
    pressure = es.diagnose_stage1_episode_pressure(
        {"facts": [{"requirements": [{"id": "R1", "delivery": "visual"}]}]},
        metric, {"hard_max_sec": 15, "max_count": 4},
    )
    assert pressure["voice_before_first_dialogue_sec"] == 16
    assert pressure["voice_through_first_dialogue_sec"] == 20
    assert pressure["longest_non_dialogue_sec"] == 16
    assert pressure["protected_voice_unit_indices"] == [3]
    assert pressure["voice_only_windows"]
    assert pressure["voice_only_dialogue_windows"] is None
    assert pressure["visual_requirement_ids"] == ["R1"]
    assert pressure["hard_reject"] is False


def _wp3_outline():
    a, b = "甲点头确认今日出发。", "乙低声答应稍后汇合。"
    return _make_outline_from_events([
        ("先行查验", [
            ("甲查看旧册。", "查看旧册", "none", "", ""),
            ("甲拿起行囊。", "拿起行囊", "none", "", ""),
        ]),
        ("分工准备", [
            (f"甲说：“{a}”", "甲确认出发", "dialogue", a, "甲"),
            (f"乙说：“{b}”", "乙答应汇合", "dialogue", b, "乙"),
            ("乙走向院门。", "乙走向院门", "none", "", ""),
        ]),
    ])


def test_wp3_actual_splitter_recovers_ordered_event_internal_dialogue_window():
    novel, plan = _wp3_outline()
    plan["evidence_locked"] = True
    schedule = es.plan_episodes(novel, plan, comfort_sec=12, hard_max_sec=15,
                                min_sec=3, max_count=2)
    assert schedule["split_reason"] == "event_internal_beat_repack"
    assert schedule["episode_count"] == 2
    assert [uid for ep in schedule["episodes"] for uid in ep["beat_uids"]] == [
        "b01", "b02", "b03", "b04", "b05",
    ]
    assert all(ep["dialogue_count"] == 1 for ep in schedule["episodes"])
    assert all(ep["est_sec"] <= 15 for ep in schedule["episodes"])
    assert all(ep["split_inside_event"] for ep in schedule["episodes"])
    assert schedule["total_est_sec"] == pytest.approx(
        sum(ep["est_sec"] for ep in schedule["episodes"]), abs=0.02,
    )


def test_wp3_no_dialogue_window_or_protected_cut_cannot_be_fabricated():
    # With contiguous order, a 16s non-dialogue prefix cannot share the first 15s episode.
    assert es._ordered_cost_windows(
        [8, 8, 3], ["A", "A", "B"], [0, 0, 1],
        hard_max_sec=15, max_count=3, require_dialogue=True,
    ) is None
    # A protected voice spanning the two adjacent atoms prohibits their sole possible cut.
    assert es._ordered_cost_windows(
        [8, 8], ["A", "A"], [1, 1], hard_max_sec=15, max_count=2,
        forbidden_cuts={1},
    ) is None
    assert es._ordered_cost_windows(
        [8, 8], ["A", "A"], [1, 1], hard_max_sec=15, max_count=2,
    ) == [(0, 1), (1, 2)]


@pytest.fixture
def episode_env(monkeypatch):
    monkeypatch.setenv(capacity.lpt.TWO_STAGE_ENV, "1")
    monkeypatch.setenv(route.ENV, "1")
    monkeypatch.setenv("EPISODE_SPLIT_ENABLED", "1")
    for key in ("EPISODE_MIN_SEC", "EPISODE_TARGET_COMFORT_SEC", "EPISODE_HARD_MAX_SEC",
                "EPISODE_MAX_COUNT", route.SEMANTIC_REVIEW_ENV):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(capacity.config, "DURATION_MAX_SEC", 170)
    monkeypatch.setattr("step01_script_gen.outline.round_archive_writer", lambda *a, **k: None)
    return {"book_index": 1, "book_name": "匿名观测卷", "chapter_index": 1}


def _plan(novel, stage1, stage2):
    result = capacity.lw.generate_lightweight_outline_result(
        novel, service=capacity._Svc([stage1, stage2]), budget_max=680,
    )
    assert result["executable"], result.get("failure")
    return novel, result["plan"]


def _long_quotes(monkeypatch, lines, events):
    cross._enable_planb(monkeypatch)
    novel = "\r\n".join(f"值班员说：“{line}”" for line in lines)
    refs = [ref for ref, (a, b) in cross._run_menu(novel).items() if novel[a:b] in lines]
    assert len(refs) == len(lines)
    statement = "值班员说明仓库核验记录流程。"
    data = cross._single_spoken_stage1(refs[0], "值班员", statement, statement)
    template = data["facts"].pop()
    data["events"] = [dict(id=f"E{i}", summary=f"值班员第{i}次说明情况。", kind="推进")
                      for i in range(1, events + 1)]
    beats = []
    for i, ref in enumerate(refs, 1):
        eid = f"E{1 + (i - 1) * events // len(refs)}"
        req = dict(template["requirements"][0], id=f"R{i}", source_id=ref, anchor_id=ref)
        data["facts"].append(dict(template, id=f"F{i}", event_id=eid,
                                  source_ids=[ref], requirements=[req]))
        beats.append(dict(event_id=eid, text="值班员说明情况。", purpose="说明情况",
                          source_id=ref, voice_id=f"V{i}", visual_ids=[], fatal_victims=[]))
    return _plan(novel, data, dict(unsupported_fact_ids=[], shot_beats=beats,
                                   end_hook="", hook_voice_ids=[]))


@pytest.mark.parametrize("repeated", [True, False])
def test_child_cross_shot_uses_local_mount_and_parent_lock(episode_env, monkeypatch, repeated):
    lines = [cross.ANON_QUOTE_24] * 12
    if not repeated:
        lines = [f"第{i:02d}次" + line[4:] for i, line in enumerate(lines)]
    # Three four-voice events cannot fit into two bins without splitting one.
    monkeypatch.setenv("EPISODE_MAX_COUNT", "2")
    novel, parent = _long_quotes(monkeypatch, lines, 2 if repeated else 3)
    schedule, children = episodes.prepare_episodes(parent, novel, episode_env, "")
    assert len(children) == 2
    if not repeated:
        assert schedule["split_reason"] == "event_internal_beat_repack"
        assert [spec["event_indices"] for spec in schedule["episodes"]] == [[0, 1], [1, 2]]
        assert [spec["est_sec"] for spec in schedule["episodes"]] == [160, 160]
    expected = [row["locked_unit_uid"] for row in parent["voice_units"]]
    visited = []
    for spec, child in zip(schedule["episodes"], children, strict=True):
        records = capacity.lpt._planb_authorized_voice_records(child)
        assert len(records) == len(spec["beat_uids"])
        visited.extend(record["unit_uid"] for record in records.values())
        assert production.admit_production_plan(child, novel)["admitted"]
    assert visited == expected
    for field in ("locked_unit_uid", "unit_uid", "speaker"):
        changed = copy.deepcopy(children[1])
        changed["voice_units"][0][field] = expected[0] if field == "locked_unit_uid" else "unbound"
        assert ("dialogue", 1) not in capacity.lpt._planb_authorized_voice_records(changed)
        with pytest.raises(ValueError):
            production.admit_production_plan(changed, novel)
    changed = copy.deepcopy(children[1])
    changed["episode_context"]["parent_beats"][0] = "b01"
    assert ("dialogue", 1) not in capacity.lpt._planb_authorized_voice_records(changed)


def test_cross_shot_windows_use_actual_child_speech_ceiling(episode_env, monkeypatch):
    novel, parent = _long_quotes(monkeypatch, [cross.ANON_QUOTE_24] * 12, 2)
    original, children = episodes.prepare_episodes(parent, novel, episode_env, "")
    first = children[0]
    bundle = production.admit_production_plan(first, novel)
    assert production.plan_voice_floor_budget(bundle)["speech_need_ms"] == 153000
    assert original["episodes"][0]["voice_sec"] == 153
    monkeypatch.setenv("EPISODE_HARD_MAX_SEC", "153")
    assert production.admit_production_plan(first, novel)["admitted"]
    monkeypatch.setenv("EPISODE_HARD_MAX_SEC", "152")
    with pytest.raises(ValueError, match="plan_voice_floor_exceeds_ceiling"):
        production.admit_production_plan(first, novel)
    schedule, children = episodes.prepare_episodes(parent, novel, episode_env, "")
    assert len(children) > 2
    assert all(spec["est_sec"] <= 152 for spec in schedule["episodes"])
    assert sum(spec["voice_sec"] for spec in schedule["episodes"]) == 306


def test_handoff_followup_blocks_old_cut_and_rebases_both_refs(episode_env):
    novel, parent = _plan(*capacity._route_tier3_payload())
    assert es.plan_episodes(novel, parent)["episodes"][0]["beat_count"] == 17
    parent["required_handoffs"] = [{
        "id": "transfer", "prop_id": "package", "giver_id": "a", "receiver_id": "b",
        "reach": {"giver": {"space_id": "station", "region_id": "left"},
                  "receiver": {"space_id": "station", "region_id": "table"}},
        "beat_ref": 17, "allow_followup_placement": {
            "beat_ref": 18, "location": {"space_id": "station", "region_id": "table"},
        },
    }]
    schedule, children = episodes.prepare_episodes(parent, novel, episode_env, "")
    assert [ep["beat_count"] for ep in schedule["episodes"]] == [16, 17, 17]
    goal, = children[1]["required_handoffs"]
    assert (goal["beat_ref"], goal["allow_followup_placement"]["beat_ref"]) == (1, 2)
    parent["required_handoffs"][0]["beat_ref"] = 1
    with pytest.raises(ValueError, match="handoff"):
        episodes.prepare_episodes(parent, novel, episode_env, "")
    parent["required_handoffs"][0]["beat_ref"] = 51
    with pytest.raises(ValueError, match="handoff"):
        es.plan_episodes(novel, parent)


def test_empty_event_requires_a_real_beat_per_window():
    units = [es._make_pack_unit(
        i, str(i), [dict(beat={"uid": str(j)}) for j in range(k)], {},
        visual_beat_sec=3.5, boundary_overhead_sec=2,
    ) for i, k in enumerate([3, 0])]
    opts = dict(hard_max_sec=13, max_count=2, require_dialogue=False, protected_keys={})
    assert not es._valid_episode_bins([[units[0]], [units[1]]], **opts)
    bins = es._repack_beat_windows(units, {}, visual_beat_sec=3.5, **opts)
    assert es._valid_episode_bins(bins, **opts)
    assert [sum(len(u["beats"]) for u in group) for group in bins] == [2, 1]
    assert [u["event_index"] for group in bins for u in group] == [0, 0, 1]


def test_retained_cost_floor_excludes_greedy_pair_estimates(episode_env):
    novel, stage1, stage2 = capacity._route_tier3_payload()
    keep = [i for i in range(50) if i % 10 != 9]
    for obj, key in ((stage1, "facts"), (stage1, "voice_picks"), (stage2, "shot_beats")):
        obj[key] = [obj[key][i] for i in keep]
    for i, beat in enumerate(stage2["shot_beats"], 1):
        beat["voice_id"] = f"V{i}"
    _, plan = _plan(novel, stage1, stage2)
    schedule = es.plan_episodes(novel, plan, comfort_sec=120, hard_max_sec=140, max_count=3)
    diag = es.diagnose_episode_capacity_overflow(novel, plan, schedule)
    assert diag["owner"] == "stage1"
    assert diag["retained_beat_floor_sec"] == 437.5
    assert diag["required_reduction_sec"] == 17.5

def test_repack_balances_tiny_tail_without_touching_earlier_windows():
    unit = es._make_pack_unit(0, "event", [
        dict(beat={"uid": f"b{i}"}) for i in range(1, 8)], {},
        visual_beat_sec=3.5, boundary_overhead_sec=2)
    opts = dict(hard_max_sec=13, max_count=3, require_dialogue=False, protected_keys={},
                visual_beat_sec=3.5)
    def sizes(bins):
        return [sum(len(u["beats"]) for u in group) for group in bins]
    assert sizes(es._repack_beat_windows([unit], {}, **opts)) == [3, 3, 1]
    balanced = es._repack_beat_windows([unit], {}, min_tail_sec=7, **opts)
    assert sizes(balanced) == [3, 2, 2]
    assert es._valid_episode_bins(balanced, hard_max_sec=13, max_count=3,
                                  require_dialogue=False, protected_keys={})
    # The only healthy cut would divide an existing handoff; keep the
    # original legal partition rather than weakening its continuity.
    assert sizes(es._repack_beat_windows([unit], {}, min_tail_sec=7,
                  handoffs=[{"b5", "b6"}], **opts)) == [3, 3, 1]
